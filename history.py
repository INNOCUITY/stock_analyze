"""Select the earliest observation, including unresolved baskets, per study episode."""

import argparse
import json
import math
from pathlib import Path
from desk import load, write
from sources import stamp
from settle import summary


def identity(x):
    return x["topic"], x["market"], x["horizon"], x["group"]


def aggregate(files):
    seen = set()
    first = {}
    n = 0
    pending = 0
    version = None
    for path in files:
        obj = load(path)
        v = obj["version"]
        if not version:
            version = v
        if version != v:
            raise ValueError("实验版本不同，分开汇总")
        if obj["run"] in seen:
            raise ValueError("不允许重复汇总同一次快照")
        seen.add(obj["run"])
        pending += obj["pending"]
        n += len(obj["results"])
        complete = {identity(x): x for x in obj["baskets"]}
        for x in obj.get("expected", obj["baskets"]):
            k = identity(x)
            order = (stamp(obj["finished"]), obj["run"])
            if k not in first or order < first[k][0]:
                first[k] = order, complete.get(k), obj["finished"], obj.get("at")
    ready = []
    cases = {}
    for k, (_, b, finished, known) in sorted(first.items()):
        if b is None:
            continue
        ready.append(b)
        topic, m, h, g = k
        if not known or h not in (5, 20):
            continue
        case = cases.setdefault((topic, m, g), dict(topic=topic, market=m, group=g, finished=finished))
        case["ex" + str(h)] = b["excess"]
        case["available" + str(h)] = known
    return dict(
        version=version,
        runs=len(seen),
        raw_labels=n,
        pending=pending,
        unresolved_groups=len(first) - len(ready),
        history=summary(dict(baskets=ready)),
        cases=list(cases.values()),
    )


def validate_archive(archive):
    """Manual seed archives use version='seed' and the same case fields as exports."""
    if not isinstance(archive, dict) or not isinstance(archive.get("cases"), list):
        raise ValueError("类比库格式有误")
    for row in archive["cases"]:
        if not all(isinstance(row.get(k), str) and row[k] for k in ("topic", "market", "group", "finished")):
            raise ValueError("类比案例缺少主题、市场、分组或完成时点")
        for h in ("5", "20"):
            if "ex" + h in row:
                if type(row["ex" + h]) not in (int, float) or not math.isfinite(row["ex" + h]):
                    raise ValueError("类比超额无效")
                stamp(row["available" + h])
    return True


def analogs(result, archive, version):
    if archive.get("version") != "seed":
        if not version or archive.get("version") != version:
            raise ValueError("版本不同")
    validate_archive(archive)
    cutoff = stamp(result["at"])
    lookup = {}
    for row in archive["cases"]:
        if stamp(row["finished"]) >= cutoff:
            continue
        item = {k: row[k] for k in ("market", "topic", "group", "finished")}
        for h in ("5", "20"):
            if "ex" + h not in row:
                continue
            known = stamp(row["available" + h])
            if not stamp(row["finished"]) < known <= cutoff:
                continue
            value = row["ex" + h]
            if type(value) in (int, float) and math.isfinite(value):
                item["ex" + h] = value
        if "ex5" in item or "ex20" in item:
            lookup[(item["topic"], item["market"], item["group"])] = item
    for c in result["cards"]:
        rows = [
            v
            for (t, m, g), v in lookup.items()
            if t == c["topic"] and g != c["group"] and m in {x["market"] for x in c["universe"]}
        ]
        c["analogs"] = sorted(rows, key=lambda v: stamp(v["finished"]), reverse=True)[:3]


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("files", nargs="*", type=Path)
    cli.add_argument("--export", type=Path)
    cli.add_argument("--validate", type=Path)
    args = cli.parse_args()
    if args.validate:
        print("类比库校验通过", len(load(args.validate)["cases"]), "个案例")
        raise SystemExit(0)
    if not args.files:
        cli.error("需要结算结果文件")
    report = aggregate(args.files)
    if args.export:
        write(args.export, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
