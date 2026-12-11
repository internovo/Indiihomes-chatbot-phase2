"""scripts/compare_indihomes_vs_propog.py: the diff it reports and the
get-new-leads shape it accepts. No network."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import compare_indihomes_vs_propog as cmp  # noqa: E402


def test_diff_reports_paths_not_values_and_ignores_fromcache():
    old = {"success": True, "fromCache": True, "projects": [{"a": 1, "phone": "9800000001"}]}
    new = {"success": True, "fromCache": False, "projects": [{"a": 2, "phone": "9800000002", "x": 0}]}
    out = cmp.diff(old, new)
    assert out == ["$.projects[0].a", "$.projects[0].phone", "$.projects[0].x (only in new)"]
    assert not any("98000" in line for line in out)
    assert cmp.diff({"projects": [1, 2]}, {"projects": [1]}) == ["$.projects (length 2 vs 1)"]
    assert cmp.diff({"fromCache": True}, {"fromCache": False}) == []


def test_lead_shape_accepts_propog_and_indihomes_ids():
    lead = {"name": "", "phone": "x", "leadSource": "Website", "projectCode": None, "projectName": None, "leadDate": "2026-12-11T00:00:00.000Z"}
    assert cmp.check_lead_shape({"success": True, "data": [{"_id": "pg_1", **lead}], "count": 1}) == []
    assert cmp.check_lead_shape({"success": True, "data": [{"id": "u-1", **lead, "status": "template_sent"}], "count": 1}) == []


def test_lead_shape_problems():
    assert "count != len(data)" in cmp.check_lead_shape({"success": True, "data": [], "count": 2})
    assert "data[0] has neither _id nor id" in cmp.check_lead_shape({"success": True, "data": [{"phone": "x"}], "count": 1})
    assert cmp.check_lead_shape([]) == ["body is not an object"]
