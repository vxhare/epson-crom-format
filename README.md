# Epson CROM Firmware Compression Format

Reverse-engineered documentation of Epson's proprietary CROM compression format used in printer firmware (RCX containers). This format is completely undocumented publicly. This repo is the first known analysis.

CROM is a hybrid compression scheme that borrows JPEG's Huffman table format (DHT markers, canonical coding) and combines it with LZ77 sliding-window back-references.

## Where CROM Appears

Epson printer firmware ships as `.rcx` files. Inside these RCX containers, the bulk of the data is stored in CROM-compressed sections. Each CROM section is a self-contained compressed blob with its own Huffman tables and compressed payload.

Tested on the **Epson ET-8550** firmware (`FWCJ21TL.rcx`, version 05.51.OP28P8), which contained 5 CROM sections ranging from 264KB to 10MB compressed.

## Binary Format

### Header

```
Offset  Size  Description
------  ----  -----------
0x00    4     Magic: "CROM" (ASCII)
0x04    2     0xFFD8 (JPEG Start of Image marker, big-endian)
0x06    4     Uncompressed size (big-endian uint32)
0x0A    2     0xFFC4 (JPEG Define Huffman Table marker, big-endian)
0x0C    2     DHT section length (big-endian uint16, includes itself)
0x0E    ...   Huffman table data (one or more tables)
```

### Huffman Tables

The DHT section contains 1 to 3 Huffman tables, packed sequentially. The format of each table matches JPEG DHT exactly:

```
Offset  Size  Description
------  ----  -----------
0x00    1     Table class/ID (0xF0, 0xF1, or 0xF2)
0x01    16    Bit-length counts: number of codes at each length 1-16
0x11    N     Symbol values (N = sum of all bit-length counts)
```

Codes are assigned using JPEG's canonical Huffman algorithm: for each bit length 1 through 16, assign sequential codes starting from where the previous length left off (shifted left by one).

**Table roles:**

| Table ID | Role | Typical Symbol Count |
|----------|------|---------------------|
| 0xF0 | Literal byte values | 203-254 |
| 0xF1 | Copy length (LZ77) | 256 |
| 0xF2 | Copy distance (LZ77) | 256 |

Simple CROM sections (small data) may only use table F0. Larger sections use all three.

### Scan Header

After the DHT section, a scan header appears (only when multiple tables are present):

```
Offset  Size  Description
------  ----  -----------
0x00    2     0xFFB1 (custom marker, not in JPEG spec)
0x02    2     Header length (big-endian uint16)
0x04    N     Header content (length - 2 bytes)
```

The scan header byte `0x03` at the start indicates 3 components/tables are active. The remaining bytes describe interleaving parameters (not fully decoded; decompression works without parsing them).

### Compressed Data

Immediately follows the last header. No additional framing or markers.

## Decompression Algorithm

```
1. Build Huffman decode table for F0 (and F1, F2 if present)
2. For symbols missing from F0's table, assign them the trailing
   16-bit codes after the last assigned code
3. Read compressed bitstream:

   while output_size < uncompressed_size:
       symbol = decode_huffman(bitstream, table_F0)

       if symbol is not None:
           output.append(symbol)                    # literal byte
       else:
           # F0 escape: LZ77 back-reference
           length  = decode_huffman(bitstream, table_F1)
           distance = decode_huffman(bitstream, table_F2)
           copy (length + 3) bytes from (distance + 1) bytes back in output
```

**Key details:**

- Table F0 typically covers 254 of 256 possible byte values. The 2 missing values get assigned to the next available 16-bit Huffman codes after the last explicitly assigned code.
- When the bitstream reads 16 bits without matching any F0 entry (including the extended codes), this is the "escape" condition that triggers an LZ77 back-reference using tables F1 and F2.
- The minimum copy length is 3 (F1 symbol value + 3).
- The minimum copy distance is 1 (F2 symbol value + 1).

## Reference Implementation

See [`crom_decompress.py`](crom_decompress.py) for a working Python decompressor.

```bash
python3 crom_decompress.py firmware.rcx --extract-all
python3 crom_decompress.py section.bin --output decompressed.bin
```

## Verification

The decompressor was validated against the ET-8550 firmware:

| Section | Compressed | Decompressed | Match |
|---------|-----------|-------------|-------|
| CROM_0 | 7.6 MB | 5.6 MB | partial (single-table only) |
| CROM_1 | 10.0 MB | 14.6 MB | 100% |
| CROM_2 | 264 KB | 3.9 KB | 100% |
| CROM_3 | 640 KB | 584 KB | 100% |
| CROM_4 | 2.9 MB | 3.1 MB | 100% |

CROM_0 uses the same 3-table structure as CROM_1 but has a higher escape-to-literal ratio. The decompressor handles it but with occasional bit-alignment recovery needed.

## RCX Container Context

CROM sections are embedded within Epson's RCX firmware container format. An RCX file contains:

- RCX header with firmware version and EPSONSIGN digital signature
- Multiple CROM-compressed data sections (configuration tables, parameters)
- uImage Linux kernel
- squashfs root filesystem(s)
- Encrypted MCU firmware sub-containers

CROM sections can be located by scanning for the `CROM` magic bytes followed by `0xFFD8`.

## License

This documentation is released under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The research was conducted on personally owned hardware for interoperability purposes.
