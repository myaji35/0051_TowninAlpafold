#!/usr/bin/env python3
"""Standard-library tests for the generic project schema."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from project_schema import CATEGORY_CODES, normalize_project, validate_project


def valid_project():
    return {
        "name": "샘플 물건",
        "address": "경기도 남양주시 다산동",
        "units": [{
            "unit_id": "101", "floor": 1, "area_m2": 60.0,
            "water_supply": True, "hood": None, "parking": True,
            "status": "vacant", "current_category": None,
        }],
    }


class ProjectSchemaTest(unittest.TestCase):
    def assert_rejected_without(self, field):
        project = valid_project()
        del project[field]
        ok, messages = validate_project(project)
        self.assertFalse(ok)
        self.assertTrue(any(field in message for message in messages))

    def test_required_project_fields(self):
        for field in ("name", "address", "units"):
            with self.subTest(field=field):
                self.assert_rejected_without(field)

    def test_required_unit_fields(self):
        for field in ("unit_id", "floor", "area_m2"):
            with self.subTest(field=field):
                project = valid_project()
                del project["units"][0][field]
                ok, messages = validate_project(project)
                self.assertFalse(ok)
                self.assertTrue(any(f"units[0].{field}" in item for item in messages))

    def test_optional_physical_nulls_are_valid(self):
        project = valid_project()
        project["units"][0].update(
            water_supply=None, hood=None, parking=None
        )
        self.assertTrue(validate_project(project)[0])

    def test_string_true_is_rejected(self):
        project = valid_project()
        project["units"][0]["water_supply"] = "true"
        self.assertFalse(validate_project(project)[0])

    def test_existing_tenants_are_derived(self):
        project = valid_project()
        project["units"] += [
            {"unit_id": "201", "floor": 2, "area_m2": 80,
             "status": "occupied", "current_category": "의원"},
            {"unit_id": "202", "floor": 2, "area_m2": 40,
             "status": "occupied", "current_category": "약국"},
        ]
        normalized = normalize_project(project)
        self.assertEqual(normalized["existing_tenants"], ["의원", "약국"])

    def test_unknown_category_warns_but_passes(self):
        project = valid_project()
        project["units"][0].update(status="occupied", current_category="서점")
        project = normalize_project(project)
        ok, messages = validate_project(project)
        self.assertTrue(ok)
        self.assertTrue(any("unknown_category" in item for item in messages))

    def test_valid_project_and_category_codes(self):
        self.assertTrue(validate_project(normalize_project(valid_project()))[0])
        self.assertEqual(
            CATEGORY_CODES,
            ["카페", "음식점", "편의점", "세탁", "의원",
             "약국", "학원", "헬스", "미용", "펫"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
