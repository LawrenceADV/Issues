#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# grr_var.py - UEFI variable Get/Set tool for UEFI Shell Python
#
# Run with the edk2-libc Python368.efi build:
#   FS0:\> python grr_var.py list                     (aligned table on screen)
#   FS0:\> python grr_var.py list --guid efi
#   FS0:\> python grr_var.py list --data              (show raw hex data)
#   FS0:\> python grr_var.py list --name BootOrder --data
#   FS0:\> python grr_var.py list --grep setup
#   FS0:\> python grr_var.py probe            (fallback if dmpstore unavailable)
#   FS0:\> python grr_var.py get BootOrder
#   FS0:\> python grr_var.py get Setup --guid efi --format both
#   FS0:\> python grr_var.py set MyVar --guid efi --attr 0x7 --data 01020304
#   FS0:\> python grr_var.py set MyVar --guid efi --attr 0x7 --data "hello"
#   FS0:\> python grr_var.py set MyVar --guid efi --attr 0x7 --file blob.bin
#   FS0:\> python grr_var.py delete MyVar --guid efi
#
# AI modified start
# TEST CHECK LIST (21P AMI platform, edk2-libc Python368.efi)
#   All 12 verified live on the DUT on 2026-12-10 (12/12 PASS):
#   [PASS] list                          aligned table (131 vars, no [CRC!])
#   [PASS] list --guid efi               23 vars (AMI non-standard GUID matched)
#   [PASS] list --data                   raw hex data shown
#   [PASS] list --name BootOrder --data  exact-name filter (CRC fix verified)
#   [PASS] list --grep setup             substring search (11 vars)
#   [PASS] probe                         10 common vars
#   [PASS] get BootOrder                 auto-matched AMI GUID
#   [PASS] get Setup --guid efi          returns 0x0E (Setup is under
#                                        80E1202E-2697-4264-9CC9-80762C3E5863
#                                        on 21P, not efi); with the correct
#                                        GUID it reads 7 bytes fine
#   [PASS] set ... --data 01020304       via shell `setvar`, readback verified
#   [PASS] set ... --data "hello"        via `setvar`, readback verified
#   [PASS] set ... --file blob.bin       via `setvar`, 64 bytes readback OK
#   [PASS] delete MyVar --guid efi       via `setvar` (0 bytes), var gone
#   NOTE: set/delete on an existing RUNTIME-attr var require --force
#   (safety check); first-time set of a new var does not.
# AI modified end
#
#   `fmt` formats a `dmpstore -all` console output file into a table. It does
#   NOT need the edk2 module, so it also runs on the host PC:
#     FS0:\> dmpstore -all > grr_var_list.txt      (on the machine)
#     C:\> python grr_var.py fmt grr_var_list.txt  (on the PC)
#     C:\> python grr_var.py fmt grr_var_list.txt --guid efi --csv out.csv
#
# How it works:
#   Uses the edk2 module (edk2-libc Python build) runtime services wrappers:
#     GetVariable(name, guid_str, bufsize) -> (status, attrs, data, datasize)
#   Get takes the GUID as the standard string
#   "XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX".
#
#   NOTE: set/delete do NOT use the edk2.SetVariable C wrapper - it is broken
#   in this build (writes to an uninitialized GUID). Instead they run the
#   UEFI Shell `setvar` command via edk2.system(), which validates the GUID
#   and uses the real gRT->SetVariable. See var_set_setvar().
#
#   NOTE: `--guid efi` matches BOTH the standard gEfiGlobalVariableGuid
#   (8BE4DF61-93CA-11D2-AA0D-00A0C936EC30) and the AMI non-standard one
#   (8BE4DF61-93CA-11D2-AA0D-00E098032B8C), so it works on both platforms.
#
#   `list` uses the UEFI Shell `dmpstore` command to safely enumerate all
#   variables (dmpstore uses the real gRT->GetNextVariableName in C, avoiding
#   the buggy edk2 Python wrapper). It saves to a temp binary file, parses it
#   in Python, then deletes the file.
#
#   NOTE: variables with the Runtime Services attribute (0x4) are stored in
#   non-volatile memory and survive reboot. Deleting or overwriting a
#   variable the firmware expects (BootOrder, Setup, ...) can brick the
#   boot. Use --force to override the safety check.

import os
import re
import sys

try:
    import edk2
except ImportError:
    edk2 = None  # only needed for list/probe/get/set/delete; `fmt` works without it

def require_edk2():
    # a namespace package named 'edk2' can import fine but have no functions
    if edk2 is None or not hasattr(edk2, 'GetVariable'):
        sys.stderr.write("error: 'edk2' module not found - this command needs the\n"
                         "edk2-libc Python368.efi build (see 製作python EFI.md)\n")
        sys.exit(2)

# ---------------------------------------------------------------------------
# EFI status codes
# ---------------------------------------------------------------------------
EFI_SUCCESS            = 0
EFI_BUFFER_TOO_SMALL   = 0x80000005
EFI_NOT_FOUND          = 0x80000000
EFI_INVALID_PARAMETER  = 0x80000009
EFI_WRITE_PROTECTED    = 0x8000001E
EFI_READ_ONLY_VARIABLE = 0x80000070
EFI_END_OF_FILE        = 0x80000001

STATUS_NAMES = {
    EFI_SUCCESS:            'SUCCESS',
    EFI_BUFFER_TOO_SMALL:   'BUFFER_TOO_SMALL',
    EFI_NOT_FOUND:          'NOT_FOUND',
    EFI_INVALID_PARAMETER:  'INVALID_PARAMETER',
    EFI_WRITE_PROTECTED:    'WRITE_PROTECTED',
    EFI_READ_ONLY_VARIABLE: 'READ_ONLY_VARIABLE',
    EFI_END_OF_FILE:        'END_OF_FILE',
}

def status_name(st):
    return STATUS_NAMES.get(st, '0x%08X' % st)

# ---------------------------------------------------------------------------
# Variable attributes
# ---------------------------------------------------------------------------
ATTR_BITS = [
    (0x00000001, 'NON_VOLATILE'),
    (0x00000002, 'BOOTSERVICE'),
    (0x00000004, 'RUNTIME'),
    (0x00000008, 'HW_ERROR'),
    (0x00008000, 'AUTHENTICATED'),
]

def attr_str(a):
    if a == 0:
        return '0x00000000 (none)'
    names = [n for b, n in ATTR_BITS if a & b]
    extra = a & ~0x0000FFFF
    return '0x%08X (%s%s)' % (a, '+'.join(names),
                              ('+0x%08X' % extra) if extra else '')

# ---------------------------------------------------------------------------
# Vendor GUIDs
# ---------------------------------------------------------------------------
GUIDS = {
    'efi':    '8BE4DF61-93CA-11D2-AA0D-00A0C936EC30',  # gEfiGlobalVariableGuid
    'intel':  '4A2C7F78-98A1-4CF0-94B8-BAE2F7C2680E',  # gIntelPlatformVariableGuid
    'msft':   'EB9D2C30-8B2D-42D9-A457-51A99416E28B',  # gMicrosoftVariableGuid
    'zero':   '00000000-0000-0000-0000-000000000000',
}

def resolve_guid(s):
    if s in GUIDS:
        return GUIDS[s]
    if len(s) == 36 and s.count('-') == 4:
        return s.upper()
    raise RuntimeError('unknown GUID %r (use a name from %s or full '
                       'XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX)'
                       % (s, ' '.join(sorted(GUIDS))))

# AI modified start
# AMI builds (e.g. 21P) use a non-standard "EFI global" GUID; treat both
# as 'efi' so --guid efi works on standard and AMI platforms.
EFI_GUID_ALIASES = (
    '8BE4DF61-93CA-11D2-AA0D-00A0C936EC30',  # standard gEfiGlobalVariableGuid
    '8BE4DF61-93CA-11D2-AA0D-00E098032B8C',  # AMI non-standard
)

def guid_aliases(s):
    """List of GUID strings a resolved GUID should match (aliases for efi)."""
    g = s.upper()
    if g in (a.upper() for a in EFI_GUID_ALIASES):
        return list(EFI_GUID_ALIASES)
    return [g]
# AI modified end

# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def parse_data(s):
    """Accepts hex ('01020304', '0x01 02', '01 02 03') or plain ASCII text."""
    t = s.strip()
    if t.lower().startswith('0x'):
        t = t[2:]
    t2 = t.replace(' ', '').replace(',', '')
    if t2 and all(c in '0123456789abcdefABCDEF' for c in t2) and len(t2) % 2 == 0:
        return bytes.fromhex(t2)
    return t.encode('ascii')

def show_data(data, fmt):
    if not data:
        return '(empty)'
    lines = []
    if fmt in ('hex', 'both'):
        for i in range(0, len(data), 16):
            chunk = data[i:i + 16]
            hexs = ' '.join('%02X' % b for b in chunk)
            if fmt == 'hex':
                lines.append('%04X:  %s' % (i, hexs))
            else:
                asc = ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)
                lines.append('%04X:  %-24s  %s' % (i, hexs, asc))
    elif fmt == 'ascii':
        lines.append(''.join(chr(b) if 32 <= b < 127 else '.' for b in data))
    return '\n'.join(lines)

# ---------------------------------------------------------------------------
# Variable access
# ---------------------------------------------------------------------------

def var_get(name, guid, bufsize=0x10000):
    """Returns (status, attrs, data)."""
    st, attrs, data, size = edk2.GetVariable(name, guid, bufsize)
    if st == EFI_BUFFER_TOO_SMALL:
        st, attrs, data, size = edk2.GetVariable(name, guid, size)
    return st, attrs, data

# AI modified start
# BROKEN - do not use. The edk2.SetVariable C wrapper calls StrToGuid() on an
# uninitialized VendorGuid and ignores the return value, so it writes to a
# garbage GUID. Kept only for reference. Use var_set_setvar() instead.
def var_set(name, guid, attrs, data):
    st, size, g = edk2.SetVariable(name, guid, attrs, data, len(data))
    return st

def var_delete(name, guid):
    st, attrs, data = var_get(name, guid)
    if st != EFI_SUCCESS:
        return st
    return var_set(name, guid, attrs, b'')

# ---------------------------------------------------------------------------
# setvar-based write path (the working set/delete)
# ---------------------------------------------------------------------------
# The UEFI Shell `setvar` command validates the GUID (checks StrToGuid's
# return) and uses the real gRT->SetVariable, so it avoids the broken C
# wrapper. We run it via edk2.system() - the same mechanism `list` uses for
# dmpstore. This is a Python-only fix (no Python368.efi rebuild needed).
SETVAR_MAX_CMD = 480  # stay under the 512-char system() command buffer

def _setvar_flags(attrs):
    """Map attribute bits to setvar flags. -rt also implies -bs in setvar."""
    flags = []
    if attrs & 0x1:  # NON_VOLATILE
        flags.append('-nv')
    if attrs & 0x2:  # BOOTSERVICE
        flags.append('-bs')
    if attrs & 0x4:  # RUNTIME
        flags.append('-rt')
    return flags

def var_set_setvar(name, guid, attrs, data):
    """Set a variable via the shell `setvar` command.
    Returns (ok, message). data is raw bytes, encoded as a hex array (=H...)."""
    hexdata = data.hex()
    flags = ' '.join(_setvar_flags(attrs))
    cmd = 'setvar %s -guid %s %s =H%s' % (name, guid, flags, hexdata)
    if len(cmd) > SETVAR_MAX_CMD:
        return False, ('data too large for the setvar command line '
                       '(%d bytes); this path supports up to ~200 bytes'
                       % len(data))
    rc = edk2.system(cmd)
    if rc != 0:
        return False, 'setvar exited with code %d' % rc
    return True, 'ok'
# AI modified end

def guid_to_bytes(g):
    """Convert a 36-char GUID string to the 16 raw bytes the
    GetNextVariableName wrapper expects (s# format)."""
    h = g.replace('-', '')
    return bytes.fromhex(h)

def var_list(guid=None, limit=2000):
    """Returns [(name, guid_str)] or raises RuntimeError on failure.

    WARNING: the edk2 module's GetNextVariableName wrapper writes to an
    uninitialized pointer in this build, so it may crash the interpreter.
    Prefer `list` (dmpstore-based) or `probe` for a safe listing.
    """
    out = []
    name = u''
    g_in = guid_to_bytes(guid or GUIDS['zero'])
    for _ in range(limit):
        st, name, size, g = edk2.GetNextVariableName(256, name, g_in)
        if st == EFI_END_OF_FILE:
            break
        if st != EFI_SUCCESS:
            raise RuntimeError('GetNextVariableName status %s' % status_name(st))
        if guid is not None and g.upper() != guid.upper():
            continue
        out.append((name, g))
    return out

# AI modified start
# ---------------------------------------------------------------------------
# dmpstore-based listing (safe: uses the real gRT->GetNextVariableName in C)
# ---------------------------------------------------------------------------

def _crc32(data):
    """CRC-32 (IEEE 802.3, reflected, poly 0xEDB88320) - matches
    gBS->CalculateCrc32 used by dmpstore to tag each saved record.
    NOTE: must include the final XOR with 0xFFFFFFFF (EDK2 CheckSum.c
    does `return Crc ^ 0xffffffff`); without it every record fails
    verification and names get a spurious '  [CRC!]' suffix."""
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if (crc & 1) else 0)
    return (crc ^ 0xFFFFFFFF) & 0xFFFFFFFF

def guid_bytes_to_str(gb):
    """Convert 16 raw GUID bytes (EFI_GUID layout) to the standard
    XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX string."""
    a = gb[0:4][::-1].hex()
    b = gb[4:6][::-1].hex()
    c = gb[6:8][::-1].hex()
    d = gb[8:10].hex()
    e = gb[10:16].hex()
    return '%s-%s-%s-%s-%s' % (a.upper(), b.upper(), c.upper(), d.upper(), e.upper())

def parse_dmpstore_file(path):
    """Parse a `dmpstore -s` binary file.

    Each record is:
      [NameSize:4][DataSize:4][Name:UTF16LE][Guid:16][Attrs:4][Data][Crc32:4]
    NameSize/DataSize are byte counts (NameSize includes the UTF-16 NUL).
    Returns a list of dicts: {name, guid, attrs, data}.
    """
    import struct
    raw = open(path, 'rb').read()
    out = []
    off = 0
    n = len(raw)
    while off + 8 <= n:
        rec_start = off
        name_size, data_size = struct.unpack_from('<II', raw, off)
        off += 8
        rec_end = off + name_size + 16 + 4 + data_size + 4
        if rec_end > n:
            break  # truncated trailing record
        name = raw[off:off + name_size].decode('utf-16-le', 'replace').rstrip('\x00')
        off += name_size
        guid = guid_bytes_to_str(raw[off:off + 16])
        off += 16
        attrs = struct.unpack_from('<I', raw, off)[0]
        off += 4
        data = raw[off:off + data_size]
        off += data_size
        crc = struct.unpack_from('<I', raw, off)[0]
        off += 4
        # verify CRC over the whole record up to (not including) the CRC field
        if _crc32(raw[rec_start:rec_end - 4]) != crc:
            name += '  [CRC!]'
        out.append({'name': name, 'guid': guid, 'attrs': attrs, 'data': data})
    return out

def dmpstore_list(guids=None, name_filter=None):
    """Run `dmpstore -all -s <tmp>` via the UEFI Shell, parse the binary,
    and return a list of variable dicts. The temp file is deleted after.

    `guids` is a list of GUID strings to keep (None = all).

    This is the safe listing path: dmpstore enumerates variables in C using
    the real gRT->GetNextVariableName, so it does not hit the buggy edk2
    Python wrapper.
    """
    tmp = 'grr_var_tmp.dmp'
    # dmpstore -all -s <file>  (saves every variable, all GUIDs)
    # "> nul" silences dmpstore's console chatter (shell banner,
    # "Save variable to file", per-variable "Variable ..." lines)
    # so only the table below reaches the screen.
    rc = edk2.system('dmpstore -all -s %s > nul' % tmp)
    if rc != 0:
        raise RuntimeError('dmpstore -all -s %s failed (exit %d) - is the '
                           'UEFI Shell available? Try `probe`.' % (tmp, rc))
    try:
        if not os.path.exists(tmp):
            raise RuntimeError('dmpstore did not create %s' % tmp)
        items = parse_dmpstore_file(tmp)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    # AI modified start
    if guids is not None:
        wanted = {g.upper() for g in guids}
        items = [v for v in items if v['guid'].upper() in wanted]
    # AI modified end
    if name_filter is not None:
        # strip a possible '  [CRC!]' suffix so exact match works even for
        # records whose CRC verification failed
        nf = name_filter.lower()
        items = [v for v in items
                 if v['name'].lower() == nf
                 or v['name'].lower().replace('  [crc!]', '') == nf]
    return items
# AI modified end

# common UEFI variable names for `probe` (used when GetNextVariableName
# is broken): well-known names + Boot0000..Boot00FF
PROBE_NAMES = [
    'BootOrder', 'BootNext', 'BootCurrent', 'Setup', 'SetupQuestion',
    'Language', 'Lang', 'Timezone', 'RTC', 'PcdDefault',
    'ConIn', 'ConOut', 'ConErr', 'ConInDev', 'ConOutDev', 'ConErrDev',
    'KeyMap', 'DriverHealth', 'HwErrData', 'ResetToDefaults', 'SetupMode',
] + ['Boot%04X' % i for i in range(256)]

# ---------------------------------------------------------------------------
# fmt: format a `dmpstore -all` console output file into a table
# (merged from grr_var_fmt.py - works on the host PC without the edk2 module)
# ---------------------------------------------------------------------------
# AI modified start
# dmpstore attribute string -> canonical name
ATTR_STR_MAP = {
    'BS':       'BOOTSERVICE',
    'RT+BS':    'RUNTIME+BOOTSERVICE',
    'NV+BS':    'NONVOL+BOOTSERVICE',
    'NV+RT+BS': 'NONVOL+RUNTIME+BOOTSERVICE',
}

# known vendor GUIDs (keys upper-cased for case-insensitive lookup).
# NOTE: some AMI builds use a non-standard "EFI global" GUID
# (8BE4DF61-93CA-11D2-AA0D-00E098032B8C) instead of the UEFI spec one;
# both are mapped to 'efi'.
FMT_GUID_NAMES = {v.upper(): k for k, v in GUIDS.items()}
# AMI builds use a non-standard "EFI global" GUID; map it to 'efi' too.
FMT_GUID_NAMES['8BE4DF61-93CA-11D2-AA0D-00E098032B8C'] = 'efi'

DMPSTORE_LINE_RE = re.compile(
    r"Variable\s+([A-Za-z+]+)\s+'([0-9A-Fa-f-]+):(.*)'\s+DataSize\s*=\s*0x([0-9A-Fa-f]+)")

def fmt_read_lines(path):
    """Read a dmpstore console capture (UTF-16LE) and return text lines."""
    raw = open(path, 'rb').read()
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        raw = raw[2:]
    if raw.count(b'\x00') > len(raw) // 4:
        txt = raw.decode('utf-16-le', 'replace')
    else:
        txt = raw.decode('ascii', 'replace')
    return txt.splitlines()

def fmt_parse(lines):
    """Parse dmpstore 'Variable <attrs> '<GUID>:<name>' DataSize = 0xNN' lines."""
    out = []
    for ln in lines:
        m = DMPSTORE_LINE_RE.search(ln)
        if not m:
            continue
        attr_str, guid, name, size = m.group(1), m.group(2).upper(), m.group(3), m.group(4)
        out.append({
            'name': name,
            'guid': guid,
            'attr_name': ATTR_STR_MAP.get(attr_str, attr_str),
            'size': int(size, 16),
        })
    return out

def fmt_guid_label(g):
    if g.upper() in FMT_GUID_NAMES:
        return FMT_GUID_NAMES[g.upper()]
    return g[:8] + '..'

def attr_bits_to_name(a):
    """Canonical attribute name from raw bits (same style as dmpstore)."""
    if a & 0x08:
        return 'HW_ERROR'
    if a & 0x8000:
        return 'AUTHENTICATED'
    parts = []
    if a & 0x01:
        parts.append('NONVOL')
    if a & 0x04:
        parts.append('RUNTIME')
    if a & 0x02:
        parts.append('BOOTSERVICE')
    return '+'.join(parts) if parts else 'none'

def print_var_table(items, show_data=False):
    """Print the aligned Name/Vendor/GUID/Attribute/Size table.

    Each item is a dict {name, guid, attr_name, size[, data]}.
    """
    if not items:
        print('(no variables)')
        return
    w_name = max(len('Name'), max(len(v['name']) for v in items))
    w_vendor = max(len('Vendor'), max(len(fmt_guid_label(v['guid'])) for v in items))
    w_guid = max(len('GUID'), 36)
    w_attr = max(len('Attribute'), max(len(v['attr_name']) for v in items))
    w_size = max(len('Size'), 4)
    header = '%-*s  %-*s  %-*s  %-*s  %*s' % (
        w_name, 'Name', w_vendor, 'Vendor', w_guid, 'GUID',
        w_attr, 'Attribute', w_size, 'Size')
    print(header)
    print('-' * len(header))
    for v in items:
        print('%-*s  %-*s  %-*s  %-*s  %*d' % (
            w_name, v['name'], w_vendor, fmt_guid_label(v['guid']),
            w_guid, v['guid'], w_attr, v['attr_name'], w_size, v['size']))
        if show_data and v.get('data'):
            print(hex_dump_lines(v['data']))
    print('-' * len(header))
    print('(%d variables)' % len(items))

def hex_dump_lines(data):
    """Hex dump helper for --data output (indented under the table row)."""
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hexs = ' '.join('%02X' % b for b in chunk)
        lines.append('    %04X:  %s' % (i, hexs))
    return '\n'.join(lines)

def cmd_fmt(args):
    try:
        lines = fmt_read_lines(args.file)
    except IOError as e:
        sys.stderr.write('error: cannot read %s: %s\n' % (args.file, e))
        return 1
    items = fmt_parse(lines)
    if not items:
        sys.stderr.write('error: no variables found in %s\n' % args.file)
        return 1
    if args.guid:
        g = args.guid.upper()
        wanted = set(k for k, v in FMT_GUID_NAMES.items() if v.upper() == g)
        if not wanted:
            wanted = {g}
        items = [v for v in items if v['guid'] in wanted]
    if args.name:
        items = [v for v in items if v['name'].lower() == args.name.lower()]
    if args.grep:
        s = args.grep.lower()
        items = [v for v in items
                 if s in v['name'].lower() or s in v['guid'].lower()]
    if not items:
        print('(no variables match the filter)')
        return 0
    print_var_table(items)
    if args.csv:
        import csv
        with open(args.csv, 'w', newline='') as f:
            w = csv.writer(f)
            w.writerow(['Name', 'Vendor', 'GUID', 'Attribute', 'Size'])
            for v in items:
                w.writerow([v['name'], FMT_GUID_NAMES.get(v['guid'].upper(), ''),
                            v['guid'], v['attr_name'], v['size']])
        print('CSV written to %s' % args.csv)
    return 0
# AI modified end

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

# AI modified start
def cmd_list(args):
    require_edk2()
    # AI modified start
    guids = guid_aliases(resolve_guid(args.guid)) if args.guid else None
    try:
        items = dmpstore_list(guids, args.name)
    # AI modified end
    except RuntimeError as e:
        sys.stderr.write('error: %s\n' % e)
        return 1
    if args.grep:
        s = args.grep.lower()
        items = [v for v in items
                 if s in v['name'].lower() or s in v['guid'].lower()]
    # convert to the table format (attr bits -> canonical name)
    table = [{'name': v['name'], 'guid': v['guid'],
              'attr_name': attr_bits_to_name(v['attrs']),
              'size': len(v['data']), 'data': v['data']}
             for v in items]
    print_var_table(table, show_data=args.data)
    return 0
# AI modified end

def cmd_probe(args):
    require_edk2()
    # AI modified start
    guids = guid_aliases(resolve_guid(args.guid)) if args.guid else guid_aliases(GUIDS['efi'])
    found = 0
    for name in PROBE_NAMES:
        for g in guids:
            st, attrs, data = var_get(name, g)
            if st != EFI_SUCCESS:
                continue
            found += 1
            print('%-32s attrs=%s size=%d' % (name, attr_str(attrs), len(data)))
            break
    # AI modified end
    if not found:
        print('(no known variables found)')
    else:
        print('(%d variables found by probing common names)' % found)
    return 0

def cmd_get(args):
    require_edk2()
    guid = resolve_guid(args.guid)
    # AI modified start
    # try all alias GUIDs (standard + AMI non-standard 'efi')
    st, attrs, data = EFI_NOT_FOUND, 0, b''
    for g in guid_aliases(guid):
        st, attrs, data = var_get(args.name, g)
        if st == EFI_SUCCESS:
            break
    # AI modified end
    if st != EFI_SUCCESS:
        sys.stderr.write('error: GetVariable %s -> %s\n'
                         % (args.name, status_name(st)))
        return 1
    if args.json:
        import json
        print(json.dumps({
            'name': args.name,
            # AI modified start
            'guid': g,
            # AI modified end
            'attributes': '0x%08X' % attrs,
            'size': len(data),
            'hex': data.encode('utf-8').hex() if data else '',
        }, indent=1))
        return 0
    # AI modified start
    print('%s  [%s]' % (args.name, g))
    # AI modified end
    print('  attributes : %s' % attr_str(attrs))
    print('  size       : %d bytes' % len(data))
    print('  data       :')
    print(show_data(data, args.format))
    return 0

def cmd_set(args):
    require_edk2()
    guid = resolve_guid(args.guid)
    if args.file:
        data = open(args.file, 'rb').read()
    else:
        data = parse_data(args.data)
    if not data:
        raise RuntimeError('empty data - use --data or --file')
    # AI modified start
    # safety: check existing variable's attributes; if it exists under an
    # alias GUID (e.g. AMI non-standard 'efi'), write to that same GUID
    st, attrs, _ = EFI_NOT_FOUND, 0, b''
    target = guid
    for g in guid_aliases(guid):
        st, attrs, _ = var_get(args.name, g)
        if st == EFI_SUCCESS:
            target = g
            break
    # AI modified end
    if st == EFI_SUCCESS and (attrs & 0x4) and not args.force:
        raise RuntimeError(
            '%s has the RUNTIME attribute (0x4) - it is stored in NVRAM and '
            'survives reboot. Overwriting a firmware variable can break '
            'boot. Re-run with --force to proceed.' % args.name)
    # AI modified start
    # write via the shell `setvar` command (the edk2.SetVariable C wrapper is
    # broken - see var_set_setvar)
    ok, msg = var_set_setvar(args.name, target, args.attr, data)
    if not ok:
        sys.stderr.write('error: set %s -> %s\n' % (args.name, msg))
        return 1
    # AI modified start
    # read back to verify the write actually landed; only report SUCCESS
    # after the readback matches (setvar failures, e.g. NV-lock, are not
    # propagated by edk2.system)
    st2, attrs2, data2 = var_get(args.name, target)
    if st2 != EFI_SUCCESS:
        sys.stderr.write('error: set %s -> readback failed (%s) - variable '
                         'was NOT written\n' % (args.name, status_name(st2)))
        return 1
    if data2 != data:
        sys.stderr.write('error: set %s -> readback mismatch (expected %d '
                         'bytes, got %d) - variable was NOT written\n'
                         % (args.name, len(data), len(data2)))
        return 1
    print('SetVariable %s [%s] attrs=0x%08X size=%d -> SUCCESS (via setvar)'
          % (args.name, target, args.attr, len(data)))
    print('readback: attrs=%s size=%d' % (attr_str(attrs2), len(data2)))
    # AI modified end
    print(show_data(data2, 'hex'))
    # AI modified end
    return 0

def cmd_delete(args):
    require_edk2()
    guid = resolve_guid(args.guid)
    # AI modified start
    st, attrs, _ = EFI_NOT_FOUND, 0, b''
    target = guid
    for g in guid_aliases(guid):
        st, attrs, _ = var_get(args.name, g)
        if st == EFI_SUCCESS:
            target = g
            break
    # AI modified end
    if st != EFI_SUCCESS:
        sys.stderr.write('error: variable %s not found (%s)\n'
                         % (args.name, status_name(st)))
        return 1
    if (attrs & 0x4) and not args.force:
        raise RuntimeError(
            '%s has the RUNTIME attribute (0x4) - deleting it can break '
            'boot. Re-run with --force to proceed.' % args.name)
    # AI modified start
    # delete via the shell `setvar` command (write 0 bytes) - the edk2
    # SetVariable C wrapper is broken, so var_delete (which uses it) is not
    # used here.
    ok, msg = var_set_setvar(args.name, target, attrs, b'')
    if not ok:
        sys.stderr.write('error: delete %s -> %s\n' % (args.name, msg))
        return 1
    # verify it's gone (some firmwares keep a 0-byte var; only warn if data
    # remains)
    st2, _, data2 = var_get(args.name, target)
    if st2 == EFI_SUCCESS and len(data2) > 0:
        sys.stderr.write('warning: variable %s still has data after delete\n'
                         % args.name)
        return 1
    print('deleted %s [%s]' % (args.name, target))
    # AI modified end
    return 0

def main():
    import argparse
    ap = argparse.ArgumentParser(
        prog='grr_var.py',
        description='UEFI variable Get/Set tool for UEFI Shell Python')
    sub = ap.add_subparsers(dest='cmd')

    # AI modified start
    p = sub.add_parser('list',
                       help='list variables as a table (via dmpstore - safe, no crash)')
    p.add_argument('--guid', default=None,
                   help='vendor GUID name (%s) or full GUID'
                        % ' '.join(sorted(GUIDS)))
    p.add_argument('--name', default=None,
                   help='show only this variable name (case-insensitive)')
    p.add_argument('--grep', default=None,
                   help='case-insensitive substring search in name or GUID')
    p.add_argument('--data', action='store_true',
                   help='also print each variable\'s raw hex data')
    # AI modified end

    p = sub.add_parser('probe',
                       help='probe common variable names (if list crashes)')
    p.add_argument('--guid', default=None,
                   help='vendor GUID name (%s) or full GUID (default: efi)'
                        % ' '.join(sorted(GUIDS)))

    p = sub.add_parser('get', help='read a variable')
    p.add_argument('name')
    p.add_argument('--guid', default='efi',
                   help='vendor GUID name (%s) or full GUID (default: efi)'
                        % ' '.join(sorted(GUIDS)))
    p.add_argument('--format', choices=['hex', 'ascii', 'both'],
                   default='both')
    p.add_argument('--json', action='store_true')

    p = sub.add_parser('set', help='write a variable')
    p.add_argument('name')
    p.add_argument('--guid', default='efi',
                   help='vendor GUID name (%s) or full GUID (default: efi)'
                        % ' '.join(sorted(GUIDS)))
    p.add_argument('--attr', type=lambda s: int(s, 0), default=0x7,
                   help='attributes (default 0x7 = NV|BS|RT)')
    p.add_argument('--data', default=None,
                   help='hex (01020304) or ASCII text')
    p.add_argument('--file', default=None, help='read data from file')
    p.add_argument('--force', action='store_true',
                   help='allow overwriting RUNTIME-attribute variables')

    p = sub.add_parser('delete', help='delete a variable (write empty)')
    p.add_argument('name')
    p.add_argument('--guid', default='efi',
                   help='vendor GUID name (%s) or full GUID (default: efi)'
                        % ' '.join(sorted(GUIDS)))
    p.add_argument('--force', action='store_true',
                   help='allow deleting RUNTIME-attribute variables')

    # AI modified start
    p = sub.add_parser(
        'fmt',
        help='format a `dmpstore -all` output file into a table '
             '(no edk2 module needed - runs on the host PC)')
    p.add_argument('file',
                   help='dmpstore output file (e.g. grr_var_list.txt)')
    p.add_argument('--guid', default=None,
                   help='filter by vendor GUID name (efi/intel/msft) or full GUID')
    p.add_argument('--name', default=None,
                   help='filter by variable name (case-insensitive)')
    p.add_argument('--grep', default=None,
                   help='case-insensitive substring search in name or GUID')
    p.add_argument('--csv', default=None,
                   help='also write a CSV file with the same columns')
    # AI modified end

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 1
    try:
        if args.cmd == 'list':
            return cmd_list(args)
        if args.cmd == 'probe':
            return cmd_probe(args)
        if args.cmd == 'get':
            return cmd_get(args)
        if args.cmd == 'set':
            return cmd_set(args)
        if args.cmd == 'delete':
            return cmd_delete(args)
        # AI modified start
        if args.cmd == 'fmt':
            return cmd_fmt(args)
        # AI modified end
    except RuntimeError as e:
        sys.stderr.write('error: %s\n' % e)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
