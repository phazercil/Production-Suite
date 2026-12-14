"""A section's tab bar in groups (Maintenance, Quality, Supervisor): the same tabs, labelled by what the work is.
Each section lists its groups; every tab is in one group. Drawn by templates/suite/_tabgroups.html."""


def tab_groups(groups, tabs, current, href, extra=None):
    """groups: [(label, [tab keys])]; tabs: [(key, label)]; href(key) -> the tab's link; extra: {key: a count}."""
    label, extra = dict(tabs), extra or {}
    return [{"label": g, "tabs": [{"k": k, "label": label[k], "href": href(k), "on": k == current, "extra": extra.get(k)} for k in ks]}
            for g, ks in groups]
