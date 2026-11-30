import csv, json, os, subprocess, time, urllib.parse
from datetime import datetime, timezone, timedelta

CSV_FILE = 'bet_ledger_tracking_odds_all.csv'
HK_TZ = timezone(timedelta(hours=8))
UTC_TZ = timezone.utc

FIELDNAMES = [
    "id", "fb", "league", "kickoff", "home", "away",
    "opening_status", "opening_captured_at", "opening_home", "opening_draw", "opening_away",
    "midnight_status", "midnight_captured_at", "midnight_home", "midnight_draw", "midnight_away",
    "within120_status", "within120_captured_at", "within120_home", "within120_draw", "within120_away",
    "within60_status", "within60_captured_at", "within60_home", "within60_draw", "within60_away",
    "within15_status", "within15_captured_at", "within15_home", "within15_draw", "within15_away",
    "overround", "signal_tags",
    "result_home", "result_away", "result_outcome", "result_checked_at"
]

HKJC_GET_URL = "https://info.cld.hkjc.com/graphql/base-get/"

QUERY_MATCH_LIST = "query matchList($startIndex:Int$endIndex:Int$startDate:String$endDate:String$matchIds:[String]$tournIds:[String]$fbOddsTypes:[FBOddsType]!$fbOddsTypesM:[FBOddsType]!$inplayOnly:Boolean$featuredMatchesOnly:Boolean$frontEndIds:[String]$earlySettlementOnly:Boolean$showAllMatch:Boolean){matches(startIndex:$startIndex endIndex:$endIndex startDate:$startDate endDate:$endDate matchIds:$matchIds tournIds:$tournIds fbOddsTypes:$fbOddsTypesM inplayOnly:$inplayOnly featuredMatchesOnly:$featuredMatchesOnly frontEndIds:$frontEndIds earlySettlementOnly:$earlySettlementOnly showAllMatch:$showAllMatch){id frontEndId matchDate kickOffTime status updateAt sequence esIndicatorEnabled homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{id frontEndId nameProfileId isInteractiveServiceAvailable code name_en name_ch}isInteractiveServiceAvailable inplayDelay venue{code name_en name_ch}tvChannels{code name_en name_ch}liveEvents{id code}featureStartTime featureMatchSequence poolInfo{normalPools inplayPools sellingPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}runningResult{homeScore awayScore corner homeCorner awayCorner}runningResultExtra{homeScore awayScore corner homeCorner awayCorner}adminOperation{remark{typ}}foPools(fbOddsTypes:$fbOddsTypes){id status oddsType instNo inplay name_ch name_en updateAt expectedSuspendDateTime lines{lineId status condition main combinations{combId str status offerEarlySettlement currentOdds selections{selId str name_ch name_en}}}}}}"

QUERY_MATCH_RESULTS = "query matchResults($startDate:String$endDate:String$startIndex:Int$endIndex:Int$teamId:String){matchNumByDate(startDate:$startDate endDate:$endDate teamId:$teamId){total}matches:matchResult(startDate:$startDate endDate:$endDate startIndex:$startIndex endIndex:$endIndex teamId:$teamId){id status frontEndId matchDayOfWeek matchNumber matchDate kickOffTime sequence homeTeam{id name_en name_ch}awayTeam{id name_en name_ch}tournament{code name_en name_ch}results{homeResult awayResult ttlCornerResult resultConfirmType payoutConfirmed stageId resultType sequence}poolInfo{payoutRefundPools refundPools ntsInfo entInfo definedPools ngsInfo{str name_en name_ch instNo}agsInfo{str name_en name_ch}}}}"

def get_gql(query, variables, retries=3):
    params = urllib.parse.urlencode({
        "query": query,
        "variables": json.dumps(variables, separators=(",", ":"))
    })
    url = f"{HKJC_GET_URL}?{params}"
    cmd = [
        "curl", "-sS", "--compressed", "--max-time", "25", url,
        "-H", "Accept: application/json",
        "-H", "Origin: https://bet.hkjc.com",
        "-H", "Referer: https://bet.hkjc.com/",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    ]
    last_err = None
    for attempt in range(retries):
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            return json.loads(res.stdout)
        except Exception as e:
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise last_err

def now_iso():
    return datetime.now(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

def parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC_TZ)
    except Exception:
        return None

def extract_had(match):
    for pool in (match.get("foPools") or []):
        if pool.get("oddsType") == "HAD":
            for line in (pool.get("lines") or []):
                odds = {str(c.get("str", "")).upper(): str(c.get("currentOdds")) for c in (line.get("combinations") or []) if c.get("currentOdds")}
                if all(k in odds for k in ("H", "D", "A")):
                    return odds["H"], odds["D"], odds["A"]
    return None

def compute_signals(row):
    tags = []
    try:
        oh, od, oa = float(row["opening_home"]), float(row["opening_draw"]), float(row["opening_away"])
        # 尋找目前最新已記錄節點賠率
        curr = None
        for prefix in ("within15", "within60", "within120", "midnight"):
            if row.get(f"{prefix}_status") == "recorded" and row.get(f"{prefix}_home"):
                curr = (float(row[f"{prefix}_home"]), float(row[f"{prefix}_draw"]), float(row[f"{prefix}_away"]), prefix)
                break
        if not curr:
            curr = (oh, od, oa, "opening")

        ch, cd, ca, stage = curr
        overround = round((1.0 / ch + 1.0 / cd + 1.0 / ca) * 100, 2)

        if stage != "opening":
            # D01: 和波單獨下跌，同時主客勝均無下跌
            if cd < od and ch >= oh and ca >= oa:
                tags.append("D01_SOLO_DRAW_DROP")
            # B06: 臨場任一項大幅下跌 >= 5%
            if (oh - ch) / oh >= 0.05:
                tags.append("B06_HOME_DROP_5PCT")
            if (od - cd) / od >= 0.05:
                tags.append("B06_DRAW_DROP_5PCT")
            if (oa - ca) / oa >= 0.05:
                tags.append("B06_AWAY_DROP_5PCT")
        return f"{overround}%", "|".join(tags)
    except Exception:
        return "", ""

def main():
    rows_by_fb, ordered_fbs = {}, []
    if os.path.exists(CSV_FILE):
        with open(CSV_FILE, "r", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                fb = (r.get("fb") or "").strip()
                if fb:
                    rows_by_fb[fb] = r
                    ordered_fbs.append(fb)

    now_utc = datetime.now(UTC_TZ)
    now_hk = now_utc.astimezone(HK_TZ)
    captured_str = now_iso()

    all_matches = []
    for start_idx in (1, 61, 121, 181, 241):
        vars_ml = {
            "fbOddsTypes": ["HAD", "EHA"], "fbOddsTypesM": ["HAD", "EHA"],
            "inplayOnly": False, "featuredMatchesOnly": False,
            "startDate": None, "endDate": None, "tournIds": None, "matchIds": None,
            "tournId": None, "tournProfileId": None, "subType": None,
            "startIndex": start_idx, "endIndex": start_idx + 59,
            "frontEndIds": None, "earlySettlementOnly": False, "showAllMatch": False,
            "tday": None, "tIdList": None
        }
        data = get_gql(QUERY_MATCH_LIST, vars_ml)
        batch = ((data.get("data") or {}).get("matches")) or []
        all_matches.extend(batch)
        if len(batch) < 60:
            break

    updated = 0
    for m in all_matches:
        fb = (m.get("frontEndId") or "").strip()
        had = extract_had(m)
        ko_dt = parse_iso(m.get("kickOffTime"))
        if not fb or not had or not ko_dt:
            continue

        ko_hk = ko_dt.astimezone(HK_TZ)
        ko_utc_str = ko_dt.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        mins_to_ko = (ko_dt - now_utc).total_seconds() / 60.0
        mid_dt_hk = ko_hk.replace(hour=0, minute=0, second=0, microsecond=0)

        if fb not in rows_by_fb:
            row = {k: "" for k in FIELDNAMES}
            row.update({
                "id": str(m.get("id", "")), "fb": fb,
                "league": ((m.get("tournament") or {}).get("name_ch") or "").strip(),
                "kickoff": ko_utc_str,
                "home": ((m.get("homeTeam") or {}).get("name_ch") or "").strip(),
                "away": ((m.get("awayTeam") or {}).get("name_ch") or "").strip(),
                "opening_status": "recorded", "opening_captured_at": captured_str,
                "opening_home": had[0], "opening_draw": had[1], "opening_away": had[2],
                "midnight_status": "not_applicable" if now_hk >= mid_dt_hk else "pending",
                "within120_status": "pending",
                "within60_status": "pending",
                "within15_status": "pending",
            })
            rows_by_fb[fb] = row
            ordered_fbs.append(fb)
        else:
            row = rows_by_fb[fb]
            row["kickoff"] = ko_utc_str
            if row.get("opening_status") != "recorded":
                row["opening_status"] = "recorded"
                row["opening_captured_at"] = captured_str
                row["opening_home"], row["opening_draw"], row["opening_away"] = had
            if not row.get("within15_status"):
                row["within15_status"] = "pending"

        if row.get("midnight_status") == "pending" and now_hk >= mid_dt_hk:
            row["midnight_status"] = "recorded"
            row["midnight_captured_at"] = captured_str
            row["midnight_home"], row["midnight_draw"], row["midnight_away"] = had

        if row.get("within120_status") != "recorded" and 0 < mins_to_ko <= 120:
            row["within120_status"] = "recorded"
            row["within120_captured_at"] = captured_str
            row["within120_home"], row["within120_draw"], row["within120_away"] = had

        if row.get("within60_status") != "recorded" and 0 < mins_to_ko <= 60:
            row["within60_status"] = "recorded"
            row["within60_captured_at"] = captured_str
            row["within60_home"], row["within60_draw"], row["within60_away"] = had

        if row.get("within15_status") != "recorded" and 0 < mins_to_ko <= 18:
            row["within15_status"] = "recorded"
            row["within15_captured_at"] = captured_str
            row["within15_home"], row["within15_draw"], row["within15_away"] = had

        row["overround"], row["signal_tags"] = compute_signals(row)
        updated += 1

    try:
        res_vars = {"variables": {"startDate": None, "endDate": None, "startIndex": None, "endIndex": None, "teamId": None}}
        res_data = get_gql(QUERY_MATCH_RESULTS, res_vars)
        for mr in (((res_data.get("data") or {}).get("matches")) or []):
            fb = (mr.get("frontEndId") or "").strip()
            if fb not in rows_by_fb or rows_by_fb[fb].get("result_outcome"):
                continue
            for r_item in (mr.get("results") or []):
                if r_item.get("stageId") == 5 or r_item.get("resultType") in ("FT", "90MIN", None):
                    if r_item.get("homeResult") is not None and r_item.get("awayResult") is not None:
                        h_sc, a_sc = int(r_item["homeResult"]), int(r_item["awayResult"])
                        rows_by_fb[fb]["result_home"] = str(h_sc)
                        rows_by_fb[fb]["result_away"] = str(a_sc)
                        rows_by_fb[fb]["result_outcome"] = "home" if h_sc > a_sc else ("away" if a_sc > h_sc else "draw")
                        rows_by_fb[fb]["result_checked_at"] = captured_str
                        break
    except Exception as e:
        print("Results note:", e)

    with open(CSV_FILE, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for fb in ordered_fbs:
            writer.writerow({k: rows_by_fb[fb].get(k, "") for k in FIELDNAMES})

    print(f"[{now_hk.strftime('%Y-%m-%d %H:%M:%S')}] HKJC fetch OK: {updated} active matches processed.")

if __name__ == "__main__":
    main()
