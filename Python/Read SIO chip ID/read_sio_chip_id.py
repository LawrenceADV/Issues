#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
read_io_uefi_interactive.py - Interactive UEFI Shell Python Script
User specifies SIO port, entry/exit keys, and expected Chip ID.

This script is designed to work with any Super I/O chip by letting
the user provide platform-specific configuration at runtime.

Usage:
  Python368.efi read_io_uefi_interactive.py
  Then follow the prompts to enter:
    - SIO Index Port (hex)
    - SIO Data Port (hex)
    - Entry Key Sequence (space-separated hex bytes)
    - Exit Key (hex)
    - Expected Chip ID (hex)
"""

import edk2

# ============================================
# Generic I/O Functions
# ============================================

def io_read8(port):
    """Read 8-bit I/O port"""
    return edk2.readio(port, 1)

def io_write8(port, value):
    """Write 8-bit I/O port"""
    edk2.writeio(port, 1, value & 0xFF)

# ============================================
# Super I/O Entry/Exit Sequences
# ============================================

def enter_sio(index_port, entry_sequence):
    """Send Super I/O entry sequence"""
    for key in entry_sequence:
        io_write8(index_port, key)

def exit_sio(index_port, exit_key):
    """Exit Super I/O configuration mode"""
    io_write8(index_port, exit_key)

# ============================================
# Register Read/Write Functions
# ============================================

def sio_read_reg(index_port, data_port, reg_addr):
    """Read Super I/O register"""
    io_write8(index_port, reg_addr)
    return io_read8(data_port)

def sio_write_reg(index_port, data_port, reg_addr, value):
    """Write Super I/O register"""
    io_write8(index_port, reg_addr)
    io_write8(data_port, value)

# ============================================
# Input Helpers
# ============================================

def prompt_hex(prompt_text, default=None):
    """Prompt user for a hex value"""
    if default is not None:
        prompt_text += f" [default: 0x{default:02X}]"
    prompt_text += ": "

    user_input = input(prompt_text).strip()

    if user_input == "" and default is not None:
        return default

    try:
        return int(user_input, 16)
    except ValueError:
        print(f"ERROR: Invalid hex input '{user_input}'")
        return None

def prompt_hex_list(prompt_text):
    """Prompt user for a list of hex bytes (space-separated)"""
    prompt_text += ": "
    user_input = input(prompt_text).strip()

    try:
        parts = user_input.split()
        return [int(p, 16) for p in parts]
    except ValueError:
        print(f"ERROR: Invalid hex input '{user_input}'")
        return None

# ============================================
# Main Program
# ============================================

def main():
    print("============================================")
    print("  Super I/O Reader - Interactive (UEFI Shell)")
    print("============================================")
    print()
    print("Please enter your platform's Super I/O configuration.")
    print("All values in hexadecimal (without 0x prefix).")
    print()

    # Step 1: Get SIO Index Port
    print("--- Step 1: SIO Port Configuration ---")
    index_port = prompt_hex("SIO Index Port (e.g., 2E, 4E, 299)")
    if index_port is None:
        return

    # Step 2: Get SIO Data Port
    data_port = prompt_hex("SIO Data Port (e.g., 2F, 4F, 29A)")
    if data_port is None:
        return

    # Step 3: Get Entry Key Sequence
    print()
    print("--- Step 2: Entry/Exit Key Configuration ---")
    print("Entry Key Sequence (space-separated hex bytes):")
    print("  Examples:")
    print("    RDC:            87 87/AA")
    print("    ASPEED AST2x00: A5 A5/AA")
    print("    IT8883:         87 01 55 55/02")
    print("    Generic ITE:    87 87")
    entry_sequence = prompt_hex_list("Entry Key Sequence")
    if entry_sequence is None or len(entry_sequence) == 0:
        print("ERROR: Entry key sequence cannot be empty.")
        return

    # Step 4: Get Exit Key
    exit_key = prompt_hex("Exit Key", default=0xAA)
    if exit_key is None:
        return

    # Step 5: Get Expected Chip ID
    print()
    print("--- Step 3: Chip ID Validation ---")
    print("Expected Chip ID (16-bit hex, read from registers 0x20-0x21):")
    print("  Examples:")
    print("    RDC A9610:  9620")
    print("    IT8883:     8883")
    print("    AST2600:    2600")
    print("    AST2500:    2500")
    expected_chip_id = prompt_hex("Expected Chip ID")
    if expected_chip_id is None:
        return

    # Display configuration summary
    print()
    print("============================================")
    print("  Configuration Summary")
    print("============================================")
    entry_str = ' '.join([f"0x{x:02X}" for x in entry_sequence])
    print(f"  Index Port:   0x{index_port:03X}")
    print(f"  Data Port:    0x{data_port:03X}")
    print(f"  Entry Key:    {entry_str}")
    print(f"  Exit Key:     0x{exit_key:02X}")
    print(f"  Expected ID:  0x{expected_chip_id:04X}")
    print("============================================")
    print()

    # Perform detection
    expected_h = (expected_chip_id >> 8) & 0xFF
    expected_l = expected_chip_id & 0xFF

    print("Sending entry sequence and reading Chip ID...")
    enter_sio(index_port, entry_sequence)

    chip_id_h = sio_read_reg(index_port, data_port, 0x20)
    chip_id_l = sio_read_reg(index_port, data_port, 0x21)

    print(f"  Read Chip ID:   0x{chip_id_h:02X}{chip_id_l:02X}")
    print(f"  Expected:       0x{expected_h:02X}{expected_l:02X}")
    print()

    if chip_id_h == expected_h and chip_id_l == expected_l:
        print("  MATCH: Chip ID matches!")
        print()
        print("  Reading registers 0x20-0x2F:")
        enter_sio(index_port, entry_sequence)

        for reg in range(0x20, 0x30):
            val = sio_read_reg(index_port, data_port, reg)
            if reg % 8 == 0:
                print(f"  0x{reg:02X}: ", end="")
            print(f"{val:02X} ", end="")
            if reg % 8 == 7:
                print()

        print()

        # Ask user if they want to read more registers
        print("  Enter register range to read (e.g., '30-3F' or 'all' for 0x00-0xFF):")
        print("  Press Enter to skip.")
        range_input = input("  > ").strip().lower()

        if range_input:
            if range_input == 'all':
                start_reg = 0x00
                end_reg = 0xFF
            elif '-' in range_input:
                try:
                    parts = range_input.split('-')
                    start_reg = int(parts[0], 16)
                    end_reg = int(parts[1], 16)
                except:
                    print("  Invalid range, skipping.")
                    start_reg = None
                    end_reg = None
            else:
                try:
                    start_reg = int(range_input, 16)
                    end_reg = start_reg + 0x0F
                except:
                    print("  Invalid input, skipping.")
                    start_reg = None
                    end_reg = None

            if start_reg is not None and end_reg is not None:
                print(f"\n  Reading registers 0x{start_reg:02X}-0x{end_reg:02X}:")
                enter_sio(index_port, entry_sequence)

                for reg in range(start_reg, end_reg + 1):
                    val = sio_read_reg(index_port, data_port, reg)
                    if reg % 16 == 0:
                        print(f"  0x{reg:02X}: ", end="")
                    print(f"{val:02X} ", end="")
                    if reg % 16 == 15:
                        print()

                print()

        exit_sio(index_port, exit_key)

        print("============================================")
        print("  SUCCESS: Chip ID validated at")
        print(f"  Port: 0x{index_port:03X}/0x{data_port:03X}")
        print("============================================")
    else:
        print("  NO MATCH: Chip ID does not match expected value.")
        exit_sio(index_port, exit_key)
        print()
        print("============================================")
        print("  FAIL: Chip ID mismatch")
        print()
        print("  Possible reasons:")
        print("    1. Incorrect Chip ID entered")
        print("    2. Wrong Index/Data port for this platform")
        print("    3. Wrong entry key sequence")
        print("    4. Super I/O chip not present")
        print("    5. Super I/O locked by BIOS/UEFI")
        print("============================================")

if __name__ == "__main__":
    main()
