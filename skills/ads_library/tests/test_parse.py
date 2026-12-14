"""Parser over the rendered text of an Ad Library search (en-US UI)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import handler as h  # noqa: E402

PAGE = """Meta Ad Library
~1.2K results
These results include ads that match your keyword search.
Active
Library ID: 111
Started running on May 8, 2026
Platforms
​
Open Dropdown
See ad details
Seller One
Sponsored
Greenhouse 3x4, frame 20x20.
0:00 / 0:40
HTTPS://SELLER-ONE.EXAMPLE
Seller One
Learn more
Active
Library ID: 222
Started running on Oct 22, 2026
Platforms
This ad has multiple versions
Open Dropdown
See ad details
Seller One
Sponsored
New greenhouse offer
SELLER-ONE.EXAMPLE
Shop now
Inactive
Library ID: 333
Started running on Jan 1, 2026 - Feb 10, 2026
See ad details
Other Shop
Sponsored
Old ad
See more
"""


def test_parse_counts_and_ages():
    res = h.parse(PAGE, today=date(2026, 10, 26))
    assert res["total"] == 1200
    ads = {a["library_id"]: a for a in res["ads"]}
    assert ads["111"]["advertiser"] == "Seller One" and ads["111"]["days"] == 171
    assert ads["111"]["domain"] == "seller-one.example"
    assert ads["111"]["text"].startswith("Greenhouse 3x4") and "Learn more" not in ads["111"]["text"]
    assert ads["222"]["multiple_versions"] and ads["222"]["days"] == 4
    assert ads["333"]["active"] is False and ads["333"]["days"] == 40


def test_summary_groups_by_advertiser():
    s = h.summarize(h.parse(PAGE, today=date(2026, 10, 26)), top=5)
    assert s["advertisers"][0]["advertiser"] == "Seller One" and s["advertisers"][0]["ads"] == 2
    assert s["age_days"] == {"90+": 1, "30-89": 1, "<7": 1}


def test_normalize_locale_host():
    url = h.normalize_url("https://ru-ru.facebook.com/ads/library/?country=UA&q=x")
    assert url == "https://www.facebook.com/ads/library/?country=UA&q=x"
