#!/usr/bin/env python3
import os
import sys
import json
import requests


BASE = os.environ.get("API_BASE", "http://localhost:5023")


def pretty(o):
    print(json.dumps(o, indent=2)[:2000])


def main():
    print("/healthz:")
    r = requests.get(f"{BASE}/healthz")
    pretty(r.json())

    print("\n/data/hlt (first 3 rows):")
    r = requests.get(f"{BASE}/data/hlt")
    j = r.json()
    pretty({"header": j.get("header"), "rows": j.get("data", [])[:3]})

    print("\n/data/l1 (first 3 rows):")
    r = requests.get(f"{BASE}/data/l1")
    j = r.json()
    pretty({"header": j.get("header"), "rows": j.get("data", [])[:3], "error": j.get("error")})


if __name__ == '__main__':
    main()


