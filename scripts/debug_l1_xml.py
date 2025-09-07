#!/usr/bin/env python3
import os
import sys
import xml.etree.ElementTree as ET


def main():
    path = os.environ.get("L1_XML_PATH") or (len(sys.argv) > 1 and sys.argv[1])
    if not path:
        print("Usage: L1_XML_PATH=/path/to/L1PSTable.xml or pass as argv1")
        sys.exit(2)
    if not os.path.exists(path):
        print(f"File not found: {path}")
        sys.exit(1)

    tree = ET.parse(path)
    root = tree.getroot()
    algs = root.findall('.//algorithm') or root.findall('.//algo')
    print(f"Found {len(algs)} algorithms")
    for i, alg in enumerate(algs[:10]):
        name = alg.get('name') or alg.get('id') or alg.tag
        p_elems = list(alg.findall('prescale')) or [child for child in list(alg) if (child.text or '').strip()]
        vals = [(e.text or '').strip() for e in p_elems]
        print(f"{i:03d}: {name} -> {vals[:8]}{'...' if len(vals) > 8 else ''}")


if __name__ == '__main__':
    main()


