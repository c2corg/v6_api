"""The ids of the EAWS regions: their form, and the regions holding them."""

import re

# FR-03, AT-07-14-01, or a region holding others (CH)
PATTERN = re.compile(r'[A-Z]{2}(-[A-Z0-9]{1,6}){0,4}')


def is_region_id(value):
    """Tell whether a string has the form of a region id."""
    return PATTERN.fullmatch(value) is not None


def region_keys(region_id):
    """Return a region id and the ids of the regions holding it."""
    # AT-07-14-01: AT-07-14, AT-07, AT; the micro-regions of SLF nest by
    # digit too: CH-4231 is in CH-423, CH-42, CH-4
    parts = region_id.split('-')
    keys = ['-'.join(parts[:i]) for i in range(1, len(parts) + 1)]
    if parts[0] == 'CH' and len(parts) == 2:
        keys += [f'CH-{parts[1][:i]}' for i in range(1, len(parts[1]))]
    return sorted(keys)
