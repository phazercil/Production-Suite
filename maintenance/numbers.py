"""In-house numbers. An asset's goes in its Tag: line + kind + count, BAR-M01 (Barbara's first machine), BAR-A07,
BAR-C112, BAR-G03 (a gauge). A spare part's: SP-00042. Given by themselves to what's added; existing assets without a
tag get theirs from Assets › Assign numbers. A number stays with the piece if it moves to another line."""
import re

KIND_LETTER = {"machine": "M", "assembly": "A", "component": "C", "instrument": "G"}


def line_codes():
    """Each line's 3-letter code: the first three letters or digits of its name (BAR, SAL, JOH), made unique (MA1, MA2)."""
    from .actions import machines
    out, used = {}, set()
    for m in machines():
        base = (re.sub(r"[^A-Za-z0-9]", "", m).upper() or "EQ")[:3].ljust(3, "X")
        code, n = base, 1
        while code in used:
            code, n = f"{base[:2]}{n}", n + 1
        used.add(code)
        out[m] = code
    return out


def next_tag(machine, kind, codes=None):
    from .models import Asset
    code = (codes or line_codes()).get(machine) or (re.sub(r"[^A-Za-z0-9]", "", machine).upper() or "EQ")[:3]
    pre = f"{code}-{KIND_LETTER.get(kind, 'C')}"
    nums = [int(m.group(1)) for t in Asset.objects.filter(tag__istartswith=pre).values_list("tag", flat=True)
            if (m := re.fullmatch(re.escape(pre) + r"(\d+)", t, re.I))]
    return f"{pre}{max(nums, default=0) + 1:02d}"


def number(a, codes=None):
    """Give an asset without a tag its number (not an equipment type's pieces). True if it got one."""
    if a.template or (a.tag or "").strip():
        return False
    a.tag = next_tag(a.machine, a.kind, codes)
    return True


def next_part_code():
    from .models import InventoryItem
    nums = [int(m.group(1)) for c in InventoryItem.objects.filter(code__istartswith="SP-").values_list("code", flat=True)
            if (m := re.fullmatch(r"SP-(\d+)", c, re.I))]
    return f"SP-{max(nums, default=0) + 1:05d}"
