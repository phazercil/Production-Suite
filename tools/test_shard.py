"""CI: split the test files into N groups of about the same number of tests, and print group K's modules.

    python tools/test_shard.py K N      ->  tests.test_a tests.test_b ...

Each file goes to the group with the fewest tests so far, biggest files first, so the groups finish together.
Every file lands in exactly one group."""
import re
import sys
from pathlib import Path


def groups(n):
    sizes = {p.stem: len(re.findall(r"^\s+def test_", p.read_text(encoding="utf-8"), re.M))
             for p in sorted(Path(__file__).resolve().parent.parent.joinpath("tests").glob("test_*.py"))}
    out = [[] for _ in range(n)]
    load = [0] * n
    for name, size in sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0])):
        i = load.index(min(load))
        out[i].append(name)
        load[i] += size
    return out, load


if __name__ == "__main__":
    k, n = int(sys.argv[1]), int(sys.argv[2])
    print(" ".join("tests." + m for m in sorted(groups(n)[0][k])))
