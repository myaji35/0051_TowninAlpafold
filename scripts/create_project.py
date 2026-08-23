#!/usr/bin/env python3
"""Create a project.json from a property overview and unit fixture."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

from project_schema import normalize_project, validate_project


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def safe_slug(name):
    slug = "-".join("".join(ch if ch.isalnum() else " " for ch in name).split())
    return slug.lower() or "project"


def load_units(path):
    if not path:
        return []
    with open(path, encoding="utf-8") as source:
        payload = json.load(source)
    if isinstance(payload, dict) and isinstance(payload.get("units"), list):
        return payload["units"]
    if not isinstance(payload, list):
        raise ValueError("units JSON은 배열이어야 합니다")
    return payload


def fetch_location(address):
    empty = {"lon": None, "lat": None, "refined_address": None, "pnu": None}
    with tempfile.TemporaryDirectory(prefix="create-project-vworld-") as temp_dir:
        command = [
            sys.executable, os.path.join(SCRIPT_DIR, "fetch_vworld.py"),
            "--address", address, "--out", temp_dir, "--name", "location",
        ]
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=45, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return empty, f"VWorld 호출 실패: {exc}"
        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            return empty, f"VWorld 호출 실패(exit {completed.returncode}): {detail}"
        try:
            with open(os.path.join(temp_dir, "location.json"), encoding="utf-8") as source:
                result = json.load(source)
            point = result["point"]
            location = {
                "lon": point["lon"],
                "lat": point["lat"],
                "refined_address": result.get("refined_address"),
                "pnu": result.get("pnu"),
            }
            return location, None
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            return empty, f"VWorld 결과 읽기 실패: {exc}"


def main():
    parser = argparse.ArgumentParser(description="범용 물건 프로젝트 생성")
    parser.add_argument("--name", required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--units-json")
    parser.add_argument("--building-type")
    parser.add_argument("--out", default="projects/")
    args = parser.parse_args()

    try:
        units = load_units(args.units_json)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"오류: units JSON을 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 1

    location, location_failure = fetch_location(args.address)
    project = {
        "project_id": safe_slug(args.name),
        "name": args.name,
        "address": args.address,
        "location": location,
        "overview": {
            "building_type": args.building_type,
            "total_floors": None,
            "completed_year": None,
            "total_units": None,
            "notes": None,
        },
        "units": units,
        "created_at": datetime.now(timezone(timedelta(hours=9))).isoformat(),
        "data_sources": {"location": "unavailable" if location_failure else "vworld"},
        "failures": [],
    }
    if location_failure:
        project["failures"].append({"step": "location", "reason": location_failure})
    project = normalize_project(project)
    ok, messages = validate_project(project)
    for message in messages:
        print(message, file=sys.stderr)
    if not ok:
        print("오류: 프로젝트 검증 실패; 파일을 생성하지 않았습니다.", file=sys.stderr)
        return 1

    output_dir = os.path.join(args.out, project["project_id"])
    output_path = os.path.join(output_dir, "project.json")
    try:
        os.makedirs(output_dir, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as output:
            json.dump(project, output, ensure_ascii=False, indent=2)
            output.write("\n")
    except OSError as exc:
        print(f"오류: 프로젝트 저장 실패: {exc}", file=sys.stderr)
        return 1
    print(f"저장 완료: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
