"""Step 1: ffprobe every sample -> results/inventory-<tag>.csv; flag personal metadata."""

import argparse

from lib import describe, sample_ids, write_csv

PERSONAL_HINTS = ("location", "iso6709", "gps", "make", "model", "creation_time",
                  "android.version", "lvmetainfo", "aigc", "author", "artist")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="run1")
    tag = ap.parse_args().tag
    rows = []
    for sid, path in sample_ids().items():
        d = describe(path)
        personal = [k for k in d.pop("metadata_keys")
                    if any(h in k.lower() for h in PERSONAL_HINTS)]
        rows.append({"id": sid, "synthetic": sid.startswith("syn"), **d,
                     "personal_metadata": ";".join(personal)})
        print(sid, d["duration_s"], f"{d['width']}x{d['height']}", d["vcodec"],
              "VFR" if d["vfr"] else "CFR", "HDR" if d["hdr"] else "SDR",
              f"{d['bitrate_mbps']} Mbit/s", "personal:", personal or "-")
    write_csv(f"inventory-{tag}.csv", rows)


if __name__ == "__main__":
    main()
