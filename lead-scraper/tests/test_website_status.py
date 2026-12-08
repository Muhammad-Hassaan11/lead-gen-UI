"""Which leads are prospects for someone selling websites?"""
import pytest

from app.csv_export import leads_to_csv
from app.jobs import Lead

BASE = dict(source_url="https://maps", business_name="Acme", phone="+1 555", status="partial")


@pytest.mark.parametrize("change,expected", [
    ({}, "none"),
    ({"website": "https://acme.co"}, "has"),
    ({"website": "https://www.facebook.com/acme"}, "social_only"),
    ({"website": "https://linktr.ee/acme"}, "social_only"),
    ({"status": "failed"}, "unknown"),          # never loaded: we cannot know
    ({"status": "running"}, "unknown"),
    ({"business_name": None}, "unknown"),
    ({"phone": None}, "unknown"),               # only half the page rendered
])
def test_website_status(change, expected):
    lead = Lead(**{**BASE, **change})
    assert lead.model_dump()["website_status"] == expected


def test_csv_has_website_status():
    assert b"Website Status" in leads_to_csv([Lead(**BASE)])
