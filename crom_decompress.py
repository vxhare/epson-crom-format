#!/usr/bin/env python3
"""
Epson CROM firmware decompressor.

Decompresses CROM-compressed sections found in Epson RCX firmware containers.
CROM uses JPEG-style Huffman coding with LZ77 back-references.

Usage:
    python3 crom_decompress.py <input> [--output <output>] [--extract-all]

    input: Either an RCX firmware file (with --extract-all) or a single CROM section
    --extract-all: Scan an RCX file and decompress all CROM sections
    --output: Output file path (for single section mode)
"""

import struct
import argparse
import sys
from pathlib import Path


class BitReader:
    """Reads individual bits from a byte buffer, MSB first."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.bit_pos = 0

    def read_bit(self) -> int | None:
        if self.pos >= len(self.data):
            return None
        bit = (self.data[self.pos] >> (7 - self.bit_pos)) & 1
        self.bit_pos += 1
        if self.bit_pos == 8:
            self.bit_pos = 0
            self.pos += 1
        return bit

    def read_symbol(self, table: dict) -> int | None:
        """Read a Huffman-coded symbol. Returns None on escape (no match)."""
        code = 0
        for bit_len in range(1, 17):
            b = self.read_bit()
            if b is None:
                return None
            code = (code << 1) | b
            if (bit_len, code) in table:
                return table[(bit_len, code)]
        return None  # escape: no match after 16 bits


def build_huffman_table(counts: list[int], symbols: list[int]) -> dict:
    """
    Build a Huffman decode table from JPEG-style bit-length counts and symbols.

    Returns dict mapping (bit_length, code) -> symbol_value.
    Missing symbols (if fewer than 256) are assigned trailing 16-bit codes.
    """
    table = {}
    code = 0
    si = 0

    for bits in range(1, 17):
        for _ in range(counts[bits - 1]):
            table[(bits, code)] = symbols[si]
            si += 1
            code += 1
        code <<= 1

    # Assign missing byte values to trailing 16-bit codes
    assigned = set(symbols)
    missing = sorted(set(range(256)) - assigned)
    # The next available 16-bit code after all assigned codes
    base_code = code >> 1  # undo the last shift
    # Actually find the correct base: last assigned code at max bit length
    max_assigned = max((c for (b, c) in table if b == max(b2 for b2, _ in table)), default=-1)
    next_code = max_assigned + 1

    # Find the actual trailing codes at 16 bits
    # After the Huffman tree is built, remaining codes at depth 16 are unassigned
    codes_at_16 = sorted(c for (b, c) in table if b == 16)
    if codes_at_16:
        trailing_start = codes_at_16[-1] + 1
    else:
        # No 16-bit codes assigned; calculate from the tree
        # After processing all bit lengths, 'code' (before last shift) gives us the start
        max_bits = max(b for b, _ in table) if table else 0
        trailing_start = 0
        code_calc = 0
        for bits in range(1, 17):
            for _ in range(counts[bits - 1]):
                code_calc += 1
            code_calc <<= 1
        # code_calc is now the first unused code at bit length 17
        # At 16 bits, the trailing codes start at code_calc >> 1
        trailing_start = code_calc >> 1

    for i, sym in enumerate(missing):
        table[(16, trailing_start + i)] = sym

    return table


def parse_crom_header(data: bytes) -> dict:
    """
    Parse a CROM section header.

    Returns dict with keys: uncompressed_size, tables, compressed_start
    """
    if data[:4] != b'CROM':
        raise ValueError("Not a CROM section (missing magic)")

    soi = struct.unpack('>H', data[4:6])[0]
    if soi != 0xFFD8:
        raise ValueError(f"Expected 0xFFD8 SOI marker, got 0x{soi:04X}")

    uncompressed_size = struct.unpack('>I', data[6:10])[0]

    dht_marker = struct.unpack('>H', data[10:12])[0]
    if dht_marker != 0xFFC4:
        raise ValueError(f"Expected 0xFFC4 DHT marker, got 0x{dht_marker:04X}")

    dht_length = struct.unpack('>H', data[12:14])[0]

    # Parse Huffman tables
    offset = 14
    remaining = dht_length - 2
    tables = {}

    while remaining > 17:
        class_id = data[offset]
        counts = list(data[offset + 1:offset + 17])
        total_sym = sum(counts)

        if total_sym == 0 or total_sym > remaining - 17:
            break

        symbols = list(data[offset + 17:offset + 17 + total_sym])
        tables[class_id] = build_huffman_table(counts, symbols)

        table_size = 1 + 16 + total_sym
        offset += table_size
        remaining -= table_size

    # Check for scan header (0xFFB1)
    compressed_start = offset
    if offset + 4 <= len(data):
        marker = struct.unpack('>H', data[offset:offset + 2])[0]
        if marker == 0xFFB1:
            scan_len = struct.unpack('>H', data[offset + 2:offset + 4])[0]
            compressed_start = offset + 2 + scan_len

    return {
        'uncompressed_size': uncompressed_size,
        'tables': tables,
        'compressed_start': compressed_start,
    }


def decompress_crom(data: bytes) -> bytes:
    """Decompress a CROM section. Input is the raw CROM data starting with 'CROM' magic."""
    header = parse_crom_header(data)
    unc_size = header['uncompressed_size']
    tables = header['tables']
    comp_start = header['compressed_start']

    t0 = tables.get(0xF0)
    t1 = tables.get(0xF1)
    t2 = tables.get(0xF2)

    if t0 is None:
        raise ValueError("Missing required Huffman table F0")

    reader = BitReader(data[comp_start:])
    output = bytearray()
    multi_table = t1 is not None and t2 is not None

    while len(output) < unc_size:
        sym = reader.read_symbol(t0)

        if sym is not None:
            output.append(sym)
        elif multi_table:
            # LZ77 back-reference
            length_sym = reader.read_symbol(t1)
            distance_sym = reader.read_symbol(t2)
            if length_sym is None or distance_sym is None:
                continue
            copy_len = length_sym + 3
            distance = distance_sym + 1
            for _ in range(copy_len):
                if len(output) > distance:
                    output.append(output[-distance])
                else:
                    output.append(0)
        else:
            # Single-table mode, no back-reference tables available
            break

    return bytes(output)


def find_crom_sections(data: bytes) -> list[tuple[int, int]]:
    """Find all CROM sections in an RCX firmware file. Returns list of (offset, estimated_size)."""
    sections = []
    pos = 0
    while True:
        pos = data.find(b'CROM', pos)
        if pos == -1:
            break
        # Verify it looks like a real CROM header
        if pos + 12 <= len(data):
            soi = struct.unpack('>H', data[pos + 4:pos + 6])[0]
            dht = struct.unpack('>H', data[pos + 10:pos + 12])[0]
            if soi == 0xFFD8 and dht == 0xFFC4:
                # Estimate size: find the next CROM or end of file
                next_crom = data.find(b'CROM', pos + 4)
                if next_crom == -1:
                    size = len(data) - pos
                else:
                    size = next_crom - pos
                sections.append((pos, size))
        pos += 4
    return sections


def main():
    parser = argparse.ArgumentParser(description='Epson CROM firmware decompressor')
    parser.add_argument('input', help='Input file (CROM section or RCX firmware)')
    parser.add_argument('--output', '-o', help='Output file (single section mode)')
    parser.add_argument('--extract-all', action='store_true',
                        help='Extract all CROM sections from an RCX file')
    parser.add_argument('--output-dir', '-d', default='.',
                        help='Output directory for --extract-all (default: current dir)')
    args = parser.parse_args()

    with open(args.input, 'rb') as f:
        data = f.read()

    if args.extract_all:
        sections = find_crom_sections(data)
        if not sections:
            print("No CROM sections found.", file=sys.stderr)
            sys.exit(1)

        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        print(f"Found {len(sections)} CROM section(s)")
        for i, (offset, size) in enumerate(sections):
            section_data = data[offset:offset + size]
            try:
                header = parse_crom_header(section_data)
                unc_size = header['uncompressed_size']
                n_tables = len(header['tables'])
                print(f"\n  CROM_{i} at 0x{offset:08X}: "
                      f"{size:,} bytes compressed, "
                      f"{unc_size:,} bytes uncompressed, "
                      f"{n_tables} table(s)")

                decompressed = decompress_crom(section_data)
                ratio = len(decompressed) / unc_size * 100

                out_path = out_dir / f"crom_{i}_dec.bin"
                with open(out_path, 'wb') as f:
                    f.write(decompressed)

                status = "OK" if len(decompressed) == unc_size else f"{ratio:.1f}%"
                print(f"    -> {out_path} ({len(decompressed):,} bytes) [{status}]")
            except Exception as e:
                print(f"    ERROR: {e}", file=sys.stderr)
    else:
        # Single section mode
        if data[:4] != b'CROM':
            print("Error: Input doesn't start with CROM magic. "
                  "Use --extract-all for RCX files.", file=sys.stderr)
            sys.exit(1)

        header = parse_crom_header(data)
        print(f"Uncompressed size: {header['uncompressed_size']:,} bytes")
        print(f"Huffman tables: {len(header['tables'])} "
              f"({', '.join(f'0x{k:02X}' for k in header['tables'])})")

        decompressed = decompress_crom(data)
        print(f"Decompressed: {len(decompressed):,} bytes "
              f"({len(decompressed) / header['uncompressed_size'] * 100:.1f}%)")

        out_path = args.output or args.input.replace('.bin', '_dec.bin')
        with open(out_path, 'wb') as f:
            f.write(decompressed)
        print(f"Saved to {out_path}")


if __name__ == '__main__':
    main()
