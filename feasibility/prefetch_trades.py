"""운영자가 /studio의 시군구별 실거래 캐시를 준비하는 명령."""

import argparse
import json
from pathlib import Path

from .fetch import property_trade_code, trade_prices

PRESETS_DIR = Path(__file__).with_name("presets")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--presets", action="store_true", help="기본 프리셋의 시군구를 조회합니다 (기본값).")
    parser.add_argument("codes", nargs="*", help="추가로 조회할 시군구 코드 (5자리)")
    args = parser.parse_args(argv)
    codes = set(args.codes)
    if args.presets or not codes:
        for path in PRESETS_DIR.glob("*.json"):
            site = json.loads(path.read_text(encoding="utf-8"))["site"]
            code = property_trade_code(site.get("lawd_cd"), site.get("pnu"),
                                       site.get("parcel_address") or site.get("address"))
            if code:
                codes.add(code)
    failed = False
    for code in sorted(codes):
        result = trade_prices(code, refresh=True)
        if result["status"] == "ok":
            print(f"{code}: {len(result['trades'])}건")
        else:
            failed = True
            print(f"{code}: {result['reason']}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
