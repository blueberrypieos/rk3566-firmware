#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026 The Blueberry Pie OS Authors
"""
Write the Anbernic RG353V's panel data overlay from Linux's two panel drivers.

usage: mkpanels.py ST7703_C NV3051D_C DTB > OUT.dtso

The overlay adds a pie,panel-ID node per panel under the DSI host's panel
node: the panel's ID, its modes, its link and its init list, as pieboot reads
them. DTB is the board's device tree, to check that the panel node exists.
"""
import re
import subprocess
import sys

TARGET = "/dsi@fe060000/panel@0"

PANELS = [
    {"id": (0x38, 0x21), "file": 0, "init": "rg353v2_init_sequence", "modes": "rg353v2_mode",
     "desc": "rg353v2_desc"},
    {"id": (0x30, 0x52), "file": 1, "init": "panel_nv3051d_init_sequence", "modes": "nv3051d_rgxx3_modes",
     "desc": "nv3051d_rg353p_info", "lanes": 4, "format": "MIPI_DSI_FMT_RGB888"},
]

MODE_FLAGS = {"DRM_MODE_FLAG_NHSYNC": "hsync-low", "DRM_MODE_FLAG_NVSYNC": "vsync-low",
              "DRM_MODE_FLAG_PHSYNC": "hsync-high", "DRM_MODE_FLAG_PVSYNC": "vsync-high"}
DSI_FLAGS = {"MIPI_DSI_MODE_VIDEO": "video", "MIPI_DSI_MODE_VIDEO_BURST": "burst",
             "MIPI_DSI_MODE_VIDEO_SYNC_PULSE": "sync-pulse", "MIPI_DSI_MODE_NO_EOT_PACKET": "no-eot",
             "MIPI_DSI_MODE_LPM": "lp-commands"}
BUS_FLAGS = {"DRM_BUS_FLAG_DE_LOW": "de-low", "DRM_BUS_FLAG_DE_HIGH": "de-high",
             "DRM_BUS_FLAG_PIXDATA_DRIVE_NEGEDGE": "pixdata-negedge",
             "DRM_BUS_FLAG_PIXDATA_DRIVE_POSEDGE": "pixdata-posedge"}
FORMATS = {"MIPI_DSI_FMT_RGB888": "rgb888"}
MODE_FIELDS = ["clock", "hdisplay", "hsync_start", "hsync_end", "htotal", "vdisplay", "vsync_start", "vsync_end",
               "vtotal"]


def fail(msg):
    sys.exit("mkpanels: " + msg)


def strip_comments(text):
    return re.sub(r"/\*.*?\*/|//[^\n]*", " ", text, flags=re.S)


def block(text, start):
    i = text.index("{", start)
    depth = 0
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[i + 1:j]
    fail("unbalanced braces")


def definition(text, pattern):
    m = re.search(pattern, text)
    if not m:
        fail("no match for " + pattern)
    return block(text, m.end() - 1 if text[m.end() - 1] == "{" else m.end())


def number(expr, defines):
    expr = expr.strip()
    if expr in defines:
        expr = defines[expr]
    if not re.fullmatch(r"[0-9xXa-fA-F+ ]+", expr):
        fail("not a sum of numbers: " + expr)
    return sum(int(t, 0) for t in expr.split("+"))


def fields(body):
    out = {}
    for m in re.finditer(r"\.(\w+)\s*=\s*([^,]+?)\s*(?:,|$)", body.strip()):
        out[m.group(1)] = m.group(2).strip()
    return out


def words(expr, table, what):
    out = []
    for t in expr.split("|"):
        t = t.strip()
        if t not in table:
            fail("unknown %s %s" % (what, t))
        out.append(table[t])
    return out


def init_list(text, name, defines):
    body = definition(text, r"\b%s\s*\([^)]*\)\s*\{" % name)
    calls = re.findall(r"(\w+)\s*\(([^;]*)\)\s*;", body)
    packets = []
    for fn, args in calls:
        if fn in ("dev_dbg", "to_mipi_dsi_device"):
            continue
        if fn != "mipi_dsi_dcs_write_seq_multi":
            fail("%s calls %s, which the overlay cannot express" % (name, fn))
        data = [number(a, defines) for a in args.split(",")[1:]]
        if not data or any(b > 0xff for b in data):
            fail("%s has a write that is not bytes" % name)
        packets.append((0x05 if len(data) == 1 else 0x15 if len(data) == 2 else 0x39, data))
    for word in ("msleep", "usleep", "mdelay", "udelay", "generic_write"):
        if word in body:
            fail("%s has %s, which the overlay cannot express" % (name, word))
    if not packets:
        fail("%s sends nothing" % name)
    return packets


def modes(text, name, defines):
    body = definition(text, r"\b%s\s*(\[\s*\])?\s*=\s*\{" % name)
    entries = [block(body, m.start()) for m in re.finditer(r"\{", body)] if "{" in body else [body]
    out = []
    for e in entries:
        f = fields(e)
        out.append(([number(f[k], defines) for k in MODE_FIELDS], words(f.get("flags", ""), MODE_FLAGS, "mode flag")
                    if f.get("flags") else []))
    return out


def main():
    if len(sys.argv) != 4:
        fail("usage: mkpanels.py ST7703_C NV3051D_C DTB")
    texts = []
    for path in sys.argv[1:3]:
        with open(path, encoding="utf-8") as f:
            texts.append(strip_comments(f.read()))
    if subprocess.run(["fdtget", sys.argv[3], TARGET, "reg"], capture_output=True).returncode:
        fail("%s has no %s" % (sys.argv[3], TARGET))
    out = ["/dts-v1/;", "/plugin/;", "", "/ {", "\tfragment@0 {", '\t\ttarget-path = "%s";' % TARGET,
           "\t\t__overlay__ {"]
    for p in PANELS:
        text = texts[p["file"]]
        defines = dict(re.findall(r"^#define\s+(\w+)\s+(\S+)\s*$", text, flags=re.M))
        packets = init_list(text, p["init"], defines)
        mlist = modes(text, p["modes"], defines)
        desc = fields(definition(text, r"\b%s\s*=\s*\{" % p["desc"]))
        lanes = int(desc["lanes"]) if "lanes" in desc else p["lanes"]
        fmt = FORMATS[desc.get("format", p.get("format"))]
        mode_flags = sorted({w for m in mlist for w in m[1]}, key=list(MODE_FLAGS.values()).index)
        if any(m[1] != mlist[0][1] for m in mlist):
            fail("the modes of %s differ in their flags" % p["modes"])
        name = "pie,panel-%02x%02x" % p["id"]
        out.append("\t\t\t%s {" % name)
        out.append("\t\t\t\tpie,id = [%s];" % " ".join("%02x" % b for b in p["id"]))
        out.append("\t\t\t\tpie,modes = %s;" % ", ".join("<%s>" % " ".join(str(v) for v in m[0]) for m in mlist))
        if mode_flags:
            out.append("\t\t\t\tpie,mode-flags = %s;" % ", ".join('"%s"' % w for w in mode_flags))
        out.append("\t\t\t\tpie,dsi-lanes = <%d>;" % lanes)
        out.append('\t\t\t\tpie,dsi-format = "%s";' % fmt)
        out.append("\t\t\t\tpie,dsi-flags = %s;" % ", ".join('"%s"' % w for w in
                                                             words(desc["mode_flags"], DSI_FLAGS, "DSI flag")))
        if "bus_flags" in desc:
            out.append("\t\t\t\tpie,bus-flags = %s;" % ", ".join('"%s"' % w for w in
                                                                 words(desc["bus_flags"], BUS_FLAGS, "bus flag")))
        out.append("\t\t\t\tpie,init = [")
        for t, data in packets:
            out.append("\t\t\t\t\t%02x %02x %s" % (t, len(data), " ".join("%02x" % b for b in data)))
        out.append("\t\t\t\t];")
        out.append("\t\t\t};")
    out += ["\t\t};", "\t};", "};"]
    print("\n".join(out))


if __name__ == "__main__":
    main()
