#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# grr_gpio.py - Intel GrandRidge (EBG-PCH) GPIO reader/writer for UEFI Shell Python
#
# Run with the edk2-libc Python368.efi build:
#   FS0:\> python368.efi grr_gpio.py info
#   FS0:\> python368.efi grr_gpio.py list
#   FS0:\> python368.efi grr_gpio.py read GPP_A0
#   FS0:\> python368.efi grr_gpio.py read GPP_A0-19
#   FS0:\> python368.efi grr_gpio.py read GPP_A
#   FS0:\> python368.efi grr_gpio.py write GPP_A0 -d in
#   FS0:\> python368.efi grr_gpio.py write GPP_A0 -d out -v 1
#   FS0:\> python368.efi grr_gpio.py raw 0 0x200
#   FS0:\> python368.efi grr_gpio.py raw 0 0x200 0x00000001
#
# How it works:
#   GrandRidge PCH GPIO registers are NOT directly memory mapped. They are
#   accessed through the P2SB (IOSF-SB) sideband bridge:
#     1. The P2SB sideband MMIO base is PCH_PCR_BASE_ADDRESS = 0xFD000000
#        (PchReservedResources.h). The P2SB PCI config space is HIDDEN by
#        BIOS, so the base is used directly; --bdf can still be given to
#        read the BAR / EPMASK from PCI config.
#     2. GPIO community MMIO base = P2SB_BASE | (PID << 16), where PID is the
#        GPIO community port id (0x6E..0x69).
#     3. Per-group registers (PADCFG, PAD_OWN, GPI_IS, ...) live at fixed
#        offsets inside each community (GpioRegsVer3.h layout).
#
#   All access goes through the edk2 module (readpci/writepci/readmem_dword/
#   writemem_dword) provided by the edk2-libc Python build.
#
#   NOTE: writing a pad that is owned by CSME/ISH, locked (PADCFGLOCK), or
#   used by a native function (eSPI/SATA/USB/...) can break the system.
#   Use -d in / -d out / -v only on pads you know are free GPIO.

import re
import sys

try:
    import edk2
except ImportError:
    sys.stderr.write("error: 'edk2' module not found - run this script with the\n"
                     "edk2-libc Python368.efi build (see 製作python EFI.md)\n")
    sys.exit(2)

# ---------------------------------------------------------------------------
# P2SB (IOSF-SB)
# ---------------------------------------------------------------------------
# Sideband MMIO base (PCH_PCR_BASE_ADDRESS in PchReservedResources.h, 16MB).
# The P2SB PCI config space is HIDDEN by BIOS (reads return 0xFFFF), so the
# MMIO base is used directly; PCI config is only needed for EPMASK/HIDE.
P2SB_VENDOR_ID      = 0x8086
P2SB_DEFAULT_BASE   = 0xFD000000
P2SB_DEFAULT_BDF    = (0, 31, 0)

R_P2SB_CFG_SBREG_BAR      = 0x10
R_P2SB_CFG_SBREG_BARH     = 0x14
R_P2SB_CFG_P2SBC          = 0xE0
B_P2SB_CFG_P2SBC_HIDE     = 0x00000100   # bit8, 2nd byte of P2SBC
R_P2SB_CFG_EPMASK0        = 0x220        # EPMASK0..7 at 0x220..0x23C

# ---------------------------------------------------------------------------
# GPIO communities (EBG-PCH)
# ---------------------------------------------------------------------------
# community index -> (PID, name)
COMMUNITIES = [
    (0x6E, 'GPIOCOM0'),
    (0x6D, 'GPIOCOM1'),
    (0x6C, 'GPIOCOM2'),
    (0x6B, 'GPIOCOM3'),
    (0x6A, 'GPIOCOM4'),
    (0x69, 'GPIOCOM5'),
]

# AI modified start
# group letter -> (community index, PADCFG base offset, PAD_OWN base offset,
#                  pad count, reg_base, lock_off)
# reg_base is added to the common per-group register offsets (HOSTSW_OWN,
# GPI_IS/IE, GPE_STS/EN, SMI_*, NMI_*): each group's registers are staggered
# by 4 bytes within the community (A/C/E/H/I/O -> 0x000, B/D/J/L -> 0x004,
# M -> 0x008, N -> 0x00C).
# lock_off is the PADCFGLOCK offset for this group: it is staggered by 8
# bytes (A/C/E/H/I/O -> 0x100, B/D/J/L -> 0x108, M -> 0x110, N -> 0x118),
# NOT by reg_base.
# (per GpioRegsVer3.h, which EbgPch's GpioV2 init + ACPI tables use).
GROUPS = {
    'A': (0, 0x700, 0xA0, 21, 0x000, 0x100),
    'B': (0, 0x850, 0xAC, 24, 0x004, 0x108),
    'C': (1, 0x700, 0xA0, 22, 0x000, 0x100),
    'D': (1, 0x860, 0xAC, 24, 0x004, 0x108),
    'O': (2, 0x700, 0xA0, 17, 0x000, 0x100),
    'E': (3, 0x700, 0xA0, 24, 0x000, 0x100),
    'H': (4, 0x700, 0xA0, 20, 0x000, 0x100),
    'J': (4, 0x840, 0xAC, 18, 0x004, 0x108),
    'I': (5, 0x700, 0xA0, 24, 0x000, 0x100),
    'L': (5, 0x880, 0xAC, 18, 0x004, 0x108),
    'M': (5, 0x9A0, 0xB8, 18, 0x008, 0x110),
    'N': (5, 0xAC0, 0xC4, 18, 0x00C, 0x118),
}
# AI modified end

# per-group register offsets inside a community (GpioRegsVer3.h)
OFF_PADCFGLOCK   = 0x100
OFF_HOSTSW_OWN   = 0x130
OFF_GPI_IS       = 0x200
OFF_GPI_IE       = 0x210
OFF_GPI_GPE_STS  = 0x230
OFF_GPI_GPE_EN   = 0x250
OFF_SMI_STS      = 0x270
OFF_SMI_EN       = 0x290
OFF_NMI_STS      = 0x2B0
OFF_NMI_EN       = 0x2D0

PADCFG_SIZE = 0x10   # 4 DWORDs per pad

MODE_NAMES = {0: 'GPIO', 1: 'NAT1', 2: 'NAT2', 3: 'NAT3', 4: 'NAT4'}

# ---------------------------------------------------------------------------
# Low level access (edk2 module)
# ---------------------------------------------------------------------------

def pci_read(b, d, f, off, size):
    return edk2.readpci(b, d, f, off, size)

def pci_write(b, d, f, off, size, val):
    edk2.writepci(b, d, f, off, size, val)

def mmio_read32(addr):
    return edk2.readmem_dword(addr & 0xFFFFFFFF, (addr >> 32) & 0xFFFFFFFF)

def mmio_write32(addr, val):
    edk2.writemem_dword(addr & 0xFFFFFFFF, (addr >> 32) & 0xFFFFFFFF, val & 0xFFFFFFFF)

# ---------------------------------------------------------------------------
# P2SB
# ---------------------------------------------------------------------------

class P2SB(object):
    def __init__(self, bdf=None, base=None):
        self.bdf = None
        self.base = None
        if base is not None:
            self.bdf = bdf
            self.base = base & 0xFFFFFFFFFFFF
            return
        self._locate(bdf)

    def _probe(self, base):
        # GPIOCOM0 (PID 0x6E) offset 0 must not read all-ones if the
        # sideband base is valid.
        return mmio_read32(base | (COMMUNITIES[0][0] << 16)) != 0xFFFFFFFF

    def _locate(self, bdf):
        # 1) explicit BDF -> read sideband BAR from PCI config
        if bdf is not None:
            self.bdf = bdf
            self.base = self._bar_from_pci(bdf)
            return
        # 2) default base (PCH_PCR_BASE_ADDRESS) - probe it
        if self._probe(P2SB_DEFAULT_BASE):
            self.base = P2SB_DEFAULT_BASE
            return
        # 3) scan bus 0 for an unhidden Intel P2SB and read its BAR
        for d in range(32):
            for f in range(8):
                if pci_read(0, d, f, 0, 2) != P2SB_VENDOR_ID:
                    continue
                try:
                    base = self._bar_from_pci((0, d, f))
                except RuntimeError:
                    continue
                if base and self._probe(base):
                    self.bdf = (0, d, f)
                    self.base = base
                    return
        raise RuntimeError(
            'P2SB sideband not found: default base 0x%08X does not respond '
            'and no unhidden P2SB on bus 0 - use --base ADDR or --bdf B:D:F'
            % P2SB_DEFAULT_BASE)

    def _bar_from_pci(self, bdf):
        b, d, f = bdf
        bar = pci_read(b, d, f, R_P2SB_CFG_SBREG_BAR, 4)
        barh = pci_read(b, d, f, R_P2SB_CFG_SBREG_BARH, 4)
        base = (bar & 0xFFFFF000) | ((barh & 0xFFFFFFFF) << 32)
        if base == 0:
            raise RuntimeError('P2SB sideband BAR is 0 - P2SB not initialized?')
        return base

    def unhide(self):
        # HIDE bit only affects PCI config reads; MMIO sideband access still
        # works, but clear it so `info`/re-runs can read config space.
        if self.bdf is None:
            return
        b, d, f = self.bdf
        val = pci_read(b, d, f, R_P2SB_CFG_P2SBC, 4)
        if val & B_P2SB_CFG_P2SBC_HIDE:
            pci_write(b, d, f, R_P2SB_CFG_P2SBC + 1, 1, val & 0xFF)

    def ep_mask(self):
        if self.bdf is None:
            return None
        b, d, f = self.bdf
        return [pci_read(b, d, f, R_P2SB_CFG_EPMASK0 + 4 * i, 4)
                for i in range(8)]

    def unmask_pid(self, pid):
        if self.bdf is None:
            return False
        b, d, f = self.bdf
        reg = R_P2SB_CFG_EPMASK0 + (pid // 32) * 4
        bit = 1 << (pid % 32)
        val = pci_read(b, d, f, reg, 4)
        if val & bit:
            pci_write(b, d, f, reg, 4, val & ~bit)
            return True
        return False

    def reg_addr(self, pid, off):
        return self.base | (pid << 16) | off

    def read32(self, pid, off):
        return mmio_read32(self.reg_addr(pid, off))

    def write32(self, pid, off, val):
        mmio_write32(self.reg_addr(pid, off), val)

# ---------------------------------------------------------------------------
# GPIO
# ---------------------------------------------------------------------------

class GPIO(object):
    def __init__(self, p2sb):
        self.p2sb = p2sb

    def _group(self, letter):
        if letter not in GROUPS:
            raise RuntimeError('unknown GPIO group %r (valid: %s)'
                               % (letter, ' '.join(sorted(GROUPS))))
        return GROUPS[letter]

    def _check_access(self, com, pid):
        if self.p2sb.read32(pid, 0) == 0xFFFFFFFF:
            self.p2sb.unmask_pid(pid)
            if self.p2sb.read32(pid, 0) == 0xFFFFFFFF:
                raise RuntimeError(
                    'community %s (PID 0x%02X) is masked and EPMASK is locked'
                    % (COMMUNITIES[com][1], pid))

    def read_pin(self, letter, idx):
        # AI modified start
        com, padcfg_base, pad_own, pad_max, reg_base, lock_off = self._group(letter)
        # AI modified end
        if idx >= pad_max:
            raise RuntimeError('GPP_%s%d out of range (max %d)'
                               % (letter, idx, pad_max - 1))
        pid = COMMUNITIES[com][0]
        self._check_access(com, pid)
        padcfg = [self.p2sb.read32(pid, padcfg_base + PADCFG_SIZE * idx + 4 * i)
                  for i in range(4)]
        # AI modified start
        # per-group registers are staggered by reg_base within the community
        # (pad_own already carries its own per-group base, so no reg_base)
        pad_own = self.p2sb.read32(pid, pad_own + 4 * idx)
        hostsw = self.p2sb.read32(pid, OFF_HOSTSW_OWN + reg_base + 4 * idx)
        gpi_is = self.p2sb.read32(pid, OFF_GPI_IS + reg_base + 4 * idx)
        gpi_ie = self.p2sb.read32(pid, OFF_GPI_IE + reg_base + 4 * idx)
        gpe_sts = self.p2sb.read32(pid, OFF_GPI_GPE_STS + reg_base + 4 * idx)
        gpe_en = self.p2sb.read32(pid, OFF_GPI_GPE_EN + reg_base + 4 * idx)
        smi_sts = self.p2sb.read32(pid, OFF_SMI_STS + reg_base + 4 * idx)
        smi_en = self.p2sb.read32(pid, OFF_SMI_EN + reg_base + 4 * idx)
        nmi_sts = self.p2sb.read32(pid, OFF_NMI_STS + reg_base + 4 * idx)
        nmi_en = self.p2sb.read32(pid, OFF_NMI_EN + reg_base + 4 * idx)
        # AI modified start
        lock = self.p2sb.read32(pid, lock_off)
        # AI modified end
        dw0 = padcfg[0]
        return {
            'name': 'GPP_%s%d' % (letter, idx),
            'community': COMMUNITIES[com][1],
            'padcfg': padcfg,
            'mode': (dw0 >> 10) & 0x7,
            'dir': (dw0 >> 8) & 0x1,          # 1 = input, 0 = output
            'rx_state': (dw0 >> 1) & 0x1,     # input state
            'tx_state': dw0 & 0x1,            # output state
            'rxinv': (dw0 >> 23) & 0x1,
            'term': (padcfg[1] >> 10) & 0xF,
            # AI modified start
            'lock': (lock >> idx) & 0x1,      # 1 = PADCFG locked for this pad
            # AI modified end
            'pad_own': pad_own,
            'hostsw_own': hostsw,
            'gpi_is': gpi_is, 'gpi_ie': gpi_ie,
            'gpe_sts': gpe_sts, 'gpe_en': gpe_en,
            'smi_sts': smi_sts, 'smi_en': smi_en,
            'nmi_sts': nmi_sts, 'nmi_en': nmi_en,
        }

    def write_pin(self, letter, idx, direction=None, value=None, force=False):
        # AI modified start
        com, padcfg_base, pad_own, pad_max, reg_base, lock_off = self._group(letter)
        # AI modified end
        if idx >= pad_max:
            raise RuntimeError('GPP_%s%d out of range (max %d)'
                               % (letter, idx, pad_max - 1))
        pid = COMMUNITIES[com][0]
        self._check_access(com, pid)
        # AI modified start
        # PADCFGLOCK is one 32-bit register per group (offset = lock_off);
        # bit N = pad N.
        lock = self.p2sb.read32(pid, lock_off)
        if lock & (1 << idx) and not force:
        # AI modified end
            raise RuntimeError(
                'GPP_%s%d PADCFG is locked (PADCFGLOCK=0x%08X) - use --force '
                'to write anyway' % (letter, idx, lock))
        addr = self.p2sb.reg_addr(pid, padcfg_base + PADCFG_SIZE * idx)
        dw0 = mmio_read32(addr)
        if ((dw0 >> 10) & 0x7) != 0 and not force:
            raise RuntimeError(
                'GPP_%s%d is in native mode (mode=%d) - use --force to '
                'switch it to GPIO' % (letter, idx, (dw0 >> 10) & 0x7))
        if direction is not None:
            dw0 = (dw0 & ~0x100) | (direction << 8)
        if value is not None:
            dw0 = (dw0 & ~0x1) | (value & 0x1)
        mmio_write32(addr, dw0)
        return mmio_read32(addr)

# ---------------------------------------------------------------------------
# Pin name table (native functions) - generated from GpioV2PinsEbg.h
# ---------------------------------------------------------------------------
# AI modified start
# UEFI Shell Python does not put the CWD on sys.path (and __file__ is not
# defined), so try the CWD first, then fall back to exec() of the file.
PINS = {}
try:
    from grr_pins_table import PINS
except ImportError:
    try:
        if '.' not in sys.path:
            sys.path.insert(0, '.')
        from grr_pins_table import PINS
    except ImportError:
        try:
            _ns = {}
            exec(open('grr_pins_table.py').read(), _ns)
            PINS = _ns.get('PINS', {})
        except Exception:
            PINS = {}
# AI modified end

# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

PIN_RE = re.compile(r'^GPP_([A-Z]+)(\d+)$')

def parse_pin_spec(spec):
    """Accepts GPP_A0, GPP_A0-19, GPP_A (whole group). Returns [(letter, idx)]."""
    m = PIN_RE.match(spec)
    if m:
        return [(m.group(1), int(m.group(2)))]
    m = re.match(r'^(GPP_[A-Z]+)(\d+)-(\d+)$', spec)
    if m:
        letter = m.group(1)[4:]
        lo, hi = int(m.group(2)), int(m.group(3))
        if lo > hi:
            lo, hi = hi, lo
        return [(letter, i) for i in range(lo, hi + 1)]
    m = re.match(r'^(GPP_[A-Z]+)$', spec)
    if m:
        letter = m.group(1)[4:]
        if letter not in GROUPS:
            raise RuntimeError('unknown group %r' % letter)
        return [(letter, i) for i in range(GROUPS[letter][3])]
    raise RuntimeError('bad pin spec %r (use GPP_A0, GPP_A0-19 or GPP_A)' % spec)

def native_of(name):
    return PINS.get(name, (None, ''))[1]

def cmd_info(args, gpio):
    p = gpio.p2sb
    if p.bdf is not None:
        b, d, f = p.bdf
        print('P2SB BDF        : %d:%02x:%d' % (b, d, f))
        print('P2SB VID:DID    : %04X:%04X' % (pci_read(b, d, f, 0, 2),
                                               pci_read(b, d, f, 2, 2)))
        p2sbc = pci_read(b, d, f, R_P2SB_CFG_P2SBC, 4)
        print('P2SBC           : 0x%08X%s' % (p2sbc,
              '  (HIDE set - config reads return 0xFFFF)' if p2sbc & B_P2SB_CFG_P2SBC_HIDE else ''))
    else:
        print('P2SB BDF        : unknown (PCI config hidden - using default base)')
    print('Sideband base   : 0x%012X' % p.base)
    masks = p.ep_mask()
    if masks is not None:
        print('EPMASK0..7      : ' + ' '.join('0x%08X' % m for m in masks))
    else:
        print('EPMASK0..7      : n/a (P2SB PCI config not accessible)')
    print('Communities:')
    for i, (pid, name) in enumerate(COMMUNITIES):
        masked = bool(masks[pid // 32] & (1 << (pid % 32))) if masks else False
        base = p.reg_addr(pid, 0)
        probe = p.read32(pid, 0)
        print('  %-9s PID=0x%02X  base=0x%012X  %s'
              % (name, pid, base,
                 'MASKED' if masked else ('ok' if probe != 0xFFFFFFFF else 'no response')))

def cmd_list(args, gpio):
    print('%-8s %-6s %s' % ('PIN', 'COM', 'NATIVE FUNCTION'))
    for name in sorted(PINS, key=lambda n: (n[4], int(n[5:]))):
        com, cmt = PINS[name]
        print('%-8s Com%-2d  %s' % (name, com, cmt))
    if not PINS:
        print('(grr_pins_table.py not found - native function names unavailable)')

def cmd_read(args, gpio):
    pins = parse_pin_spec(args.pin)
    rows = []
    for letter, idx in pins:
        info = gpio.read_pin(letter, idx)
        rows.append(info)
    if args.json:
        import json
        print(json.dumps(rows, indent=1))
        return
    hdr = '%-8s %-9s %-5s %-4s %-4s %-4s %-4s %-10s %s' % (
        'PIN', 'COMMUNITY', 'MODE', 'DIR', 'IN', 'OUT', 'OWN', 'PADCFG0', 'NATIVE')
    print(hdr)
    print('-' * len(hdr))
    for r in rows:
        print('%-8s %-9s %-5s %-4s %-4d %-4d %-4d 0x%08X %s' % (
            r['name'], r['community'],
            MODE_NAMES.get(r['mode'], '?'),
            'in' if r['dir'] else 'out',
            r['rx_state'], r['tx_state'], r['pad_own'],
            r['padcfg'][0], native_of(r['name'])))
    if args.verbose and rows:
        r = rows[0]
        print('\nDetail for %s:' % r['name'])
        for i, v in enumerate(r['padcfg']):
            print('  PADCFG%d = 0x%08X' % (i, v))
        print('  HOSTSW_OWN=0x%08X GPI_IS=0x%08X GPI_IE=0x%08X'
              % (r['hostsw_own'], r['gpi_is'], r['gpi_ie']))
        print('  GPE_STS=0x%08X GPE_EN=0x%08X SMI_STS=0x%08X SMI_EN=0x%08X'
              % (r['gpe_sts'], r['gpe_en'], r['smi_sts'], r['smi_en']))
        print('  NMI_STS=0x%08X NMI_EN=0x%08X' % (r['nmi_sts'], r['nmi_en']))

def cmd_write(args, gpio):
    direction = None
    value = None
    if args.direction == 'in':
        direction = 1
    elif args.direction == 'out':
        direction = 0
    if args.value is not None:
        value = args.value & 0x1
    if direction is None and value is None:
        raise RuntimeError('nothing to write - use -d in|out and/or -v 0|1')
    for letter, idx in parse_pin_spec(args.pin):
        dw0 = gpio.write_pin(letter, idx, direction, value, force=args.force)
        print('GPP_%s%d PADCFG0 = 0x%08X (mode=%s dir=%s out=%d)' % (
            letter, idx, dw0,
            MODE_NAMES.get((dw0 >> 10) & 0x7, '?'),
            'in' if (dw0 & 0x100) else 'out', dw0 & 0x1))

def cmd_raw(args, gpio):
    com = args.community
    if com >= len(COMMUNITIES):
        raise RuntimeError('community must be 0..%d' % (len(COMMUNITIES) - 1))
    pid = COMMUNITIES[com][0]
    if args.value is None:
        print('community %d (PID 0x%02X) offset 0x%04X = 0x%08X'
              % (com, pid, args.offset, gpio.p2sb.read32(pid, args.offset)))
    else:
        gpio.p2sb.write32(pid, args.offset, args.value)
        print('wrote 0x%08X -> community %d offset 0x%04X (readback 0x%08X)'
              % (args.value, com, args.offset, gpio.p2sb.read32(pid, args.offset)))

def main():
    import argparse
    ap = argparse.ArgumentParser(
        prog='grr_gpio.py',
        description='Intel GrandRidge (EBG-PCH) GPIO tool for UEFI Shell Python')
    ap.add_argument('--bdf', default=None, metavar='B:D:F',
                    help='P2SB PCI location to read the sideband BAR from')
    ap.add_argument('--base', default=None, metavar='ADDR',
                    help='override P2SB sideband base (default 0xFD000000, hex ok)')
    sub = ap.add_subparsers(dest='cmd')

    sub.add_parser('info', help='show P2SB / GPIO community status')
    sub.add_parser('list', help='list all GPIO pins and native functions')

    p = sub.add_parser('read', help='read GPIO pin state')
    p.add_argument('pin', help='GPP_A0 | GPP_A0-19 | GPP_A')
    p.add_argument('-v', '--verbose', action='store_true',
                   help='dump all registers of the first pin')
    p.add_argument('--json', action='store_true', help='JSON output')

    p = sub.add_parser('write', help='write GPIO pin direction/value')
    p.add_argument('pin', help='GPP_A0 | GPP_A0-19 | GPP_A')
    p.add_argument('-d', '--direction', choices=['in', 'out'],
                   help='pad direction')
    p.add_argument('-v', '--value', type=lambda s: int(s, 0),
                   help='output value 0/1')
    p.add_argument('--force', action='store_true',
                   help='write even if pad is locked or in native mode')

    p = sub.add_parser('raw', help='raw community register access')
    p.add_argument('community', type=lambda s: int(s, 0), help='0..5')
    p.add_argument('offset', type=lambda s: int(s, 0), help='register offset')
    p.add_argument('value', nargs='?', type=lambda s: int(s, 0),
                   help='value to write (omit to read)')

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 1

    bdf = None
    if args.bdf:
        parts = args.bdf.split(':')
        if len(parts) != 3:
            ap.error('--bdf must be B:D:F')
        bdf = tuple(int(x, 0) for x in parts)
    base = int(args.base, 0) if args.base else None

    try:
        p2sb = P2SB(bdf=bdf, base=base)
        gpio = GPIO(p2sb)
        if args.cmd == 'info':
            cmd_info(args, gpio)
        elif args.cmd == 'list':
            cmd_list(args, gpio)
        elif args.cmd == 'read':
            cmd_read(args, gpio)
        elif args.cmd == 'write':
            cmd_write(args, gpio)
        elif args.cmd == 'raw':
            cmd_raw(args, gpio)
    except RuntimeError as e:
        sys.stderr.write('error: %s\n' % e)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
