#!/usr/bin/env python3
"""Hämtar Vendelas träningsdata från Garmin Connect Personal API,
räknar fram belastning/återhämtning och skriver en KRYPTERAD fil till site/data.enc.json.

Miljövariabler (sätts som GitHub-secrets):
  GARMIN_API_KEY  – personlig nyckel från connect.garmin.com (saknas => exempeldata)
  DATA_PASSWORD   – lösenordet du låser upp sidan med

OBS: repot är publikt och Actions-loggar syns för alla. Skriptet skriver därför
aldrig ut några värden, bara antal poster och fältnamn.
"""
import base64, datetime as dt, json, math, os, random, sys, urllib.error, urllib.request
from collections import defaultdict

BASE = "https://personal.connectapi.garmin.com"
TOKEN_URL = BASE + "/personalapitoken-service/personal-api/personal-api-key/token"
DAYS = 182
TODAY = dt.date.today()
START = TODAY - dt.timedelta(days=DAYS - 1)

def log(msg):
    print(msg, flush=True)

# ---------------------------------------------------------------- Garmin
class Garmin:
    def __init__(self, key):
        self.token = self._token(key)

    def _token(self, key):
        req = urllib.request.Request(TOKEN_URL, method="POST", data=b"",
                                     headers={"Authorization": f"ApiKey {key}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode().strip()
        # Svaret kan vara ren text (JWT) eller JSON
        if body.startswith("{"):
            j = json.loads(body)
            return j.get("access_token") or j.get("accessToken") or j.get("token")
        return body.strip('"')

    def get(self, path):
        req = urllib.request.Request(BASE + path, headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            log(f"  ! {path.split('?')[0]} -> HTTP {e.code}")
            return None
        except Exception as e:  # noqa
            log(f"  ! {path.split('?')[0]} -> {type(e).__name__}")
            return None

def chunks(start, end, size):
    cur = start
    while cur <= end:
        stop = min(cur + dt.timedelta(days=size - 1), end)
        yield cur, stop
        cur = stop + dt.timedelta(days=1)

def find_daily(obj, out=None):
    """Plockar alla dict:ar som har ett datumfält, oavsett hur Garmin nästlar svaret."""
    if out is None:
        out = []
    if isinstance(obj, dict):
        if any(k in obj for k in ("calendarDate", "summaryDate", "date")) and len(obj) > 2:
            out.append(obj)
            return out  # gå inte ner i nästlade poster (t.ex. tupplurar)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                find_daily(v, out)
    elif isinstance(obj, list):
        for v in obj:
            find_daily(v, out)
    return out

def dget(d, *keys):
    for k in keys:
        cur = d
        ok = True
        for part in k.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok and cur is not None:
            return cur
    return None

def day_of(d):
    v = dget(d, "calendarDate", "summaryDate", "date")
    return str(v)[:10] if v else None

def fetch_real(key):
    g = Garmin(key)
    log("Token OK")
    raw = {"activities": [], "hrv": [], "sleep": [], "daily": [], "zones": None, "cycle": None}

    # Pass
    start = 0
    while True:
        page = g.get(f"/activitylist-service/activities/search/activities?start={start}&limit=100"
                     f"&startDate={START}&endDate={TODAY}")
        if not page:
            break
        items = page if isinstance(page, list) else page.get("activityList") or page.get("activities") or []
        raw["activities"] += items
        if len(items) < 100:
            break
        start += 100
    log(f"Pass: {len(raw['activities'])}")

    for a, b in chunks(START, TODAY, 28):
        raw["hrv"] += find_daily(g.get(f"/hrv-service/hrv/daily/{a}/{b}"))
    for a, b in chunks(START, TODAY, 31):
        raw["sleep"] += find_daily(g.get(f"/sleep-service/sleep/dailySleepSummariesByDate?startDate={a}&endDate={b}"))
        raw["daily"] += find_daily(g.get(f"/usersummary-service/v2/dailysummaries?startDate={a}&endDate={b}"))
    raw["calendar"] = []
    for k in range(2):
        mm = (TODAY.month - 1 + k) % 12
        yy = TODAY.year + (TODAY.month - 1 + k) // 12
        cal = g.get(f"/calendar-service/year/{yy}/month/{mm}")
        if isinstance(cal, dict):
            raw["calendar"] += cal.get("calendarItems") or []
    log(f"Garmin-kalender: {len(raw['calendar'])} poster")
    raw["weight"] = find_daily(g.get(f"/weight-service/weight/range/{START}/{TODAY}?includeAll=true"))
    raw["zones"] = g.get("/biometric-service/heartRateZones/v2")
    raw["cycle"] = g.get(f"/periodichealth-service/menstrualcycle/dayview/{TODAY}?todayDate={TODAY}")
    for k in ("hrv", "sleep", "daily", "weight"):
        keys = sorted(set().union(*[set(x.keys()) for x in raw[k]])) if raw[k] else []
        log(f"{k}: {len(raw[k])} poster")
    if isinstance(raw["cycle"], dict):
        log("cykel-fält: " + ", ".join(sorted(raw["cycle"].keys())))
    return normalise(raw)

# ---------------------------------------------------------------- normalisering
SPORT = {
    "Sim": ("swim", "sim"),
    "Cykel": ("cycl", "bik", "ride", "gravel", "spinning", "cykel"),
    "Löpning": ("run", "treadmill", "löp", "jogg"),
    "Styrka": ("strength", "weight", "hiit", "styrka", "gym"),
}

def sport_of(type_key):
    t = (type_key or "").lower()
    if "triathlon" in t or "multi" in t:
        return "Triathlon"
    for name, keys in SPORT.items():
        if any(k in t for k in keys):
            return name
    return "Övrigt"

def est_load(duration_s, avg_hr, max_hr, rest_hr):
    """hrTSS-uppskattning om Garmin inte ger träningsbelastning."""
    if not duration_s:
        return 0
    if not avg_hr or not max_hr:
        return round(duration_s / 3600 * 50)
    rest = rest_hr or 50
    lthr = rest + 0.85 * (max_hr - rest)
    intensity = max(0.3, (avg_hr - rest) / max(1, lthr - rest))
    return round(duration_s / 3600 * intensity ** 2 * 100)

def normalise(raw):
    zones = raw.get("zones")
    max_hr = None
    if isinstance(zones, list):
        for z in zones:
            max_hr = max_hr or dget(z, "maxHeartRateUsed", "maxHeartRate")
    elif isinstance(zones, dict):
        max_hr = dget(zones, "maxHeartRateUsed", "maxHeartRate")

    daily = {}
    for d in raw["daily"]:
        k = day_of(d)
        if not k:
            continue
        daily[k] = {
            "rhr": dget(d, "heartRate.restingValue", "restingHeartRate", "restingHeartRateValue"),
            "stress": dget(d, "stress.avgLevel", "averageStressLevel"),
            "bbHigh": dget(d, "bodyBattery.maxValue", "bodyBatteryHighestValue"),
            "bbLow": dget(d, "bodyBattery.minValue", "bodyBatteryLowestValue"),
            "steps": dget(d, "movement.steps", "totalSteps"),
        }
    hrv = {}
    for d in raw["hrv"]:
        k = day_of(d)
        if not k:
            continue
        hrv[k] = {
            "night": dget(d, "lastNightAvg", "lastNight", "hrvValue"),
            "week": dget(d, "weeklyAvg"),
            "low": dget(d, "baseline.balancedLow", "baselineLow"),
            "high": dget(d, "baseline.balancedUpper", "baselineUpper", "baselineHigh"),
            "status": dget(d, "status"),
        }
    sleep = {}
    for d in raw["sleep"]:
        k = day_of(d)
        if not k:
            continue
        secs = dget(d, "sleepTimeSeconds", "totalSleepSeconds", "sleepTimeInSeconds", "durationInSeconds")
        if not secs:
            continue
        sleep[k] = {
            "hours": round(secs / 3600, 2),
            "score": dget(d, "sleepScores.overall.value", "overallSleepScore.value", "sleepScore", "overallSleepScore"),
            "deep": round((dget(d, "deepSleepSeconds", "deepSleepDurationInSeconds") or 0) / 3600, 2),
            "rem": round((dget(d, "remSleepSeconds", "remSleepInSeconds", "remSleepDurationInSeconds") or 0) / 3600, 2),
            "light": round((dget(d, "lightSleepSeconds", "lightSleepDurationInSeconds") or 0) / 3600, 2),
            "need": dget(d, "sleepNeed.actual", "sleepNeed.baseline", "sleepNeed"),
            "resp": dget(d, "averageRespirationValue"),
            "sleepHr": dget(d, "avgHeartRate"),
        }

    rhr_vals = [v["rhr"] for v in daily.values() if v.get("rhr")]
    rest_hr = sorted(rhr_vals)[len(rhr_vals) // 2] if rhr_vals else None
    if not max_hr:
        hrs = [a.get("maxHR") for a in raw["activities"] if a.get("maxHR")]
        max_hr = max(hrs) if hrs else None

    acts = []
    for a in raw["activities"]:
        start = str(a.get("startTimeLocal") or a.get("startTimeGMT") or "")
        if not start:
            continue
        tk = dget(a, "activityType.typeKey", "activityTypeDTO.typeKey", "activityType") or ""
        dur = a.get("movingDuration") or a.get("duration") or 0
        load = a.get("activityTrainingLoad")
        est = load is None
        if est:
            load = est_load(a.get("duration"), a.get("averageHR"), max_hr, rest_hr)
        acts.append({
            "id": a.get("activityId"),
            "name": a.get("activityName") or tk,
            "start": start[:16].replace("T", " "),
            "date": start[:10],
            "sport": sport_of(tk if isinstance(tk, str) else str(tk)),
            "type": tk,
            "dur": round(dur),
            "dist": round(a.get("distance") or 0),
            "hr": a.get("averageHR"),
            "maxHr": a.get("maxHR"),
            "speed": a.get("averageSpeed"),
            "power": a.get("avgPower") or a.get("averagePower"),
            "np": a.get("normPower"),
            "load": round(load or 0),
            "loadEst": est,
            "te": a.get("aerobicTrainingEffect"),
            "teAn": a.get("anaerobicTrainingEffect"),
            "elev": a.get("elevationGain"),
            "vo2": a.get("vO2MaxValue"),
            "kcal": a.get("calories"),
            "z": [round(a.get(f"hrTimeInZone_{i}") or 0) for i in range(1, 6)],
            "cad": a.get("averageRunningCadenceInStepsPerMinute") or a.get("averageBikingCadenceInRevPerMinute"),
            "gct": a.get("avgGroundContactTime"),
            "vo": a.get("avgVerticalOscillation"),
            "stride": a.get("avgStrideLength"),
            "gap": a.get("avgGradeAdjustedSpeed"),
            "swolf": a.get("averageSwolf"),
            "maxPower": a.get("maxPower"),
            "f1k": a.get("fastestSplit_1000"),
            "f5k": a.get("fastestSplit_5000"),
            "f10k": a.get("fastestSplit_10000"),
            "fhm": a.get("fastestSplit_21098"),
            "pr": bool(a.get("isPR")),
        })
    acts.sort(key=lambda x: x["start"], reverse=True)

    cycle = None
    c = raw.get("cycle")
    if isinstance(c, dict):
        cycle = {
            "day": dget(c, "dayInCycle", "currentDayInCycle", "cycleDay", "dayOfCycle"),
            "phase": dget(c, "currentPhase", "phase", "phaseType", "cyclePhase"),
            "length": dget(c, "cycleLength", "predictedCycleLength"),
        }
        if not any(cycle.values()):
            cycle = None
    weights = {}
    for w in raw.get("weight") or []:
        k, v = day_of(w), dget(w, "weight", "weightInGrams")
        if k and isinstance(v, (int, float)):
            weights[k] = round(v / 1000, 1) if v > 1000 else round(v, 1)
    out = build(acts, daily, hrv, sleep, cycle, max_hr, rest_hr, demo=False, weights=weights)
    planned = []
    for it in raw.get("calendar") or []:
        if str(it.get("itemType", "")).lower() != "workout":
            continue
        d = str(it.get("date") or "")[:10]
        if not d:
            continue
        title = it.get("title") or it.get("workoutName") or "Pass"
        tk = it.get("sportTypeKey") or dget(it, "sportType.sportTypeKey") or ""
        dur = it.get("duration") or it.get("estimatedDurationInSecs")
        planned.append({"date": d, "time": None, "title": title, "desc": "", "sport": sport_of(f"{tk} {title}"),
                        "dur": round(dur) if isinstance(dur, (int, float)) and dur > 0 else None, "tss": None})
    out["planned"] = planned
    return out

# ---------------------------------------------------------------- beräkningar
def build(acts, daily, hrv, sleep, cycle, max_hr, rest_hr, demo, weights=None):
    wt = weights or {}
    days = [(START + dt.timedelta(days=i)).isoformat() for i in range(DAYS)]
    load_by_day = defaultdict(float)
    for a in acts:
        load_by_day[a["date"]] += a["load"]

    ctl = atl = 0.0
    series = []
    kc, ka = 1 - math.exp(-1 / 42), 1 - math.exp(-1 / 7)
    for d in days:
        tsb = ctl - atl
        l = load_by_day.get(d, 0)
        ctl += (l - ctl) * kc
        atl += (l - atl) * ka
        h, s, y = hrv.get(d, {}), sleep.get(d, {}), daily.get(d, {})
        series.append({
            "d": d, "load": round(l), "ctl": round(ctl, 1), "atl": round(atl, 1), "tsb": round(tsb, 1),
            "hrv": h.get("night"), "hrvWeek": h.get("week"), "hrvLow": h.get("low"), "hrvHigh": h.get("high"),
            "sleepH": s.get("hours"), "sleepScore": s.get("score"),
            "deep": s.get("deep"), "rem": s.get("rem"), "light": s.get("light"),
            "need": round(s["need"] / 60, 2) if isinstance(s.get("need"), (int, float)) and s["need"] > 24 else s.get("need"),
            "resp": s.get("resp"), "weight": wt.get(d),
            "rhr": y.get("rhr"), "stress": y.get("stress"), "bbHigh": y.get("bbHigh"), "bbLow": y.get("bbLow"),
        })

    # Veckovolym per sport (12 veckor, måndag som veckostart)
    weeks = []
    monday = TODAY - dt.timedelta(days=TODAY.weekday())
    for w in range(25, -1, -1):
        ws = monday - dt.timedelta(weeks=w)
        we = ws + dt.timedelta(days=6)
        row = {"week": ws.isoformat(), "load": 0, "hours": {}, "km": {}}
        for a in acts:
            ad = dt.date.fromisoformat(a["date"])
            if ws <= ad <= we:
                row["hours"][a["sport"]] = round(row["hours"].get(a["sport"], 0) + a["dur"] / 3600, 2)
                row["km"][a["sport"]] = round(row["km"].get(a["sport"], 0) + a["dist"] / 1000, 1)
                row["load"] += a["load"]
        weeks.append(row)

    ramp = round(series[-1]["ctl"] - series[-8]["ctl"], 1) if len(series) > 8 else None
    readiness = compute_readiness(series)
    return {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "demo": demo, "maxHr": max_hr, "restHr": rest_hr,
        "series": series, "weeks": weeks, "activities": acts[:300],
        "ramp": ramp, "readiness": readiness, "cycle": cycle,
    }

def last_val(series, key, n=3):
    for row in reversed(series[-n:]):
        if row.get(key) is not None:
            return row[key]
    return None

def avg(vals):
    vals = [v for v in vals if v is not None]
    return sum(vals) / len(vals) if vals else None

def compute_readiness(series):
    parts, reasons = [], []
    today = series[-1]
    hrv, low, high = last_val(series, "hrv", 2), last_val(series, "hrvLow", 7), last_val(series, "hrvHigh", 7)
    if hrv is not None:
        if low is None or high is None:
            base = avg([r["hrv"] for r in series[-30:]])
            low, high = (base * 0.92, base * 1.08) if base else (None, None)
        if low and high:
            if hrv < low:
                parts.append(40); reasons.append("HRV under ditt normalspann")
            elif hrv > high:
                parts.append(80); reasons.append("HRV över ditt normalspann")
            else:
                parts.append(90); reasons.append("HRV inom ditt normalspann")
    rhr = last_val(series, "rhr", 2)
    rhr7 = avg([r["rhr"] for r in series[-8:-1]])
    if rhr and rhr7:
        diff = rhr - rhr7
        parts.append(max(20, min(100, 85 - diff * 8)))
        if diff >= 3:
            reasons.append(f"Vilopuls {diff:.0f} slag över snittet")
        elif diff <= -2:
            reasons.append("Vilopulsen är låg – bra tecken")
    sh, ss = last_val(series, "sleepH", 2), last_val(series, "sleepScore", 2)
    if ss is not None:
        parts.append(ss)
        if ss < 60:
            reasons.append("Svag sömn i natt")
    elif sh is not None:
        parts.append(max(20, min(100, sh / 8 * 90)))
    if sh is not None and sh < 6.5:
        reasons.append(f"Bara {sh:.1f} h sömn")
    tsb = today["tsb"]
    parts.append(max(20, min(100, 75 + tsb * 1.5)))
    if tsb < -25:
        reasons.append("Hög trötthet i kroppen (låg form)")
    elif tsb > 10:
        reasons.append("Utvilad – bra läge för kvalitet")
    score = round(avg(parts)) if parts else None
    return {"score": score, "reasons": reasons[:4]}

# ---------------------------------------------------------------- TrainingPeaks (kalenderflöde .ics)
import re

def _ics_unescape(s):
    return s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")

def _dur_from_text(text):
    """Letar planerad tid i titel/beskrivning: 1:30:00, 1:30, 90 min, 1.5 h, 1h30."""
    t = text.lower()
    m = re.search(r"(?:planned|planerad|time|tid|duration)[^0-9]{0,20}(\d{1,2}):(\d{2})(?::(\d{2}))?", t)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3) or 0)
    m = re.search(r"\b(\d{1,2}):(\d{2}):(\d{2})\b", t)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    m = re.search(r"\b(\d{1,2})\s*h\s*(\d{1,2})\b", t)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60
    m = re.search(r"\b(\d+(?:[.,]\d+)?)\s*(?:h|hr|hrs|hours|tim)\b", t)
    if m:
        return round(float(m.group(1).replace(",", ".")) * 3600)
    m = re.search(r"\b(\d{2,3})\s*(?:min|mins|minutes|minuter)\b", t)
    if m:
        return int(m.group(1)) * 60
    return None

def _tss_from_text(text):
    m = re.search(r"\btss[^0-9]{0,10}(\d{1,3})", text.lower())
    return int(m.group(1)) if m else None

def _parse_dt(val):
    v = val.strip()
    if len(v) == 8:
        return dt.date(int(v[:4]), int(v[4:6]), int(v[6:8])), None
    d = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        d = d.replace(tzinfo=dt.timezone.utc).astimezone(dt.timezone(dt.timedelta(hours=1)))
    return d.date(), d

def fetch_trainingpeaks(url):
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 traning-dashboard"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode("utf-8", "replace")
    lines = []
    for line in raw.splitlines():
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    events, cur = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            events.append(cur); cur = None
        elif cur is not None and ":" in line:
            k, v = line.split(":", 1)
            cur[k.split(";")[0]] = v
    out = []
    for e in events:
        if "DTSTART" not in e:
            continue
        day, start = _parse_dt(e["DTSTART"])
        title = _ics_unescape(e.get("SUMMARY", "")).strip()
        desc = _ics_unescape(e.get("DESCRIPTION", "")).strip()
        dur = None
        if start and "DTEND" in e:
            _, end = _parse_dt(e["DTEND"])
            if end and end > start:
                dur = int((end - start).total_seconds())
        dur = _dur_from_text(title + "\n" + desc) or dur
        out.append({
            "date": day.isoformat(), "time": start.strftime("%H:%M") if start else None,
            "title": title, "desc": desc[:600], "sport": sport_of(title + " " + desc[:80]),
            "dur": dur, "tss": _tss_from_text(desc),
        })
    out.sort(key=lambda x: (x["date"], x["time"] or ""))
    log(f"TrainingPeaks: {len(out)} planerade pass")
    return out

def week_overview(acts, planned):
    monday = TODAY - dt.timedelta(days=TODAY.weekday())
    days = []
    for i in range(7):
        d = (monday + dt.timedelta(days=i)).isoformat()
        days.append({
            "d": d,
            "done": [{"sport": a["sport"], "dur": a["dur"], "dist": a["dist"], "name": a["name"], "load": a["load"]} for a in acts if a["date"] == d],
            "plan": [p for p in planned if p["date"] == d],
        })
    return days

# ---------------------------------------------------------------- exempeldata
def demo_data():
    rnd = random.Random(7)
    acts, daily, hrv, sleep = [], {}, {}, {}
    plan = {0: [], 1: [("Sim", 3000, 3300, "lap_swimming"), ("Löpning", 8000, 2700, "running")],
            2: [("Cykel", 50000, 6300, "indoor_cycling")], 3: [("Löpning", 12000, 3900, "running"), ("Styrka", 0, 2700, "strength_training")],
            4: [("Sim", 2500, 2900, "lap_swimming")], 5: [("Cykel", 90000, 11400, "road_biking")],
            6: [("Löpning", 18000, 6200, "running"), ("Sim", 2000, 2400, "open_water_swimming")]}
    names = {"Sim": "Simning", "Cykel": "Cykelpass", "Löpning": "Löpning", "Styrka": "Styrka"}
    hr_base = {"Sim": 138, "Cykel": 140, "Löpning": 150, "Styrka": 120}
    aid = 1000
    for i in range(DAYS):
        d = START + dt.timedelta(days=i)
        build_factor = 0.8 + i / DAYS * 0.35
        recovery_week = (i // 7) % 4 == 3
        fatigue = 0
        for sport, dist, dur, tk in plan[d.weekday()]:
            f = build_factor * (0.65 if recovery_week else 1) * rnd.uniform(0.85, 1.12)
            dur2, dist2 = dur * f, dist * f
            hr = hr_base[sport] + rnd.randint(-6, 8)
            speed = dist2 / dur2 if dist2 else None
            aid += 1
            load = est_load(dur2, hr, 192, 48)
            fatigue += load
            acts.append({"id": aid, "name": names[sport], "start": f"{d} 0{rnd.randint(6,9)}:{rnd.randint(10,59)}",
                         "date": d.isoformat(), "sport": sport, "type": tk, "dur": round(dur2), "dist": round(dist2),
                         "hr": hr, "maxHr": hr + rnd.randint(15, 28), "speed": speed,
                         "power": round(175 * rnd.uniform(.9, 1.1)) if sport == "Cykel" else None, "np": None,
                         "load": load, "loadEst": False, "te": round(rnd.uniform(2.4, 4.2), 1), "teAn": round(rnd.uniform(0.3, 2.5), 1),
                         "elev": round(rnd.uniform(20, 600)) if sport in ("Cykel", "Löpning") else None,
                         "vo2": round(52 + i / DAYS * 2 + rnd.uniform(-.4, .4), 1) if sport == "Löpning" else None, "kcal": round(dur2 / 60 * 10),
                         "cad": rnd.randint(168, 178) if sport == "Löpning" else (rnd.randint(82, 92) if sport == "Cykel" else None),
                         "gct": rnd.randint(235, 255) if sport == "Löpning" else None, "vo": round(rnd.uniform(8.2, 9.4), 1) if sport == "Löpning" else None,
                         "stride": round(rnd.uniform(1.05, 1.2), 2) if sport == "Löpning" else None, "gap": speed, "swolf": rnd.randint(36, 42) if sport == "Sim" else None,
                         "maxPower": None, "f1k": round(1000 / speed * .93) if sport == "Löpning" else None, "f5k": round(5000 / speed * .97) if sport == "Löpning" and dist2 >= 5000 else None,
                         "f10k": round(10000 / speed) if sport == "Löpning" and dist2 >= 10000 else None, "fhm": None, "pr": False,
                         "z": [round(dur2 * w) for w in ((.15, .55, .2, .08, .02) if (i + aid) % 3 else (.1, .35, .25, .22, .08))]})
        base = 62 + i / DAYS * 4
        hrv[d.isoformat()] = {"night": round(base + rnd.uniform(-9, 8) - fatigue / 60), "week": round(base),
                              "low": round(base - 7), "high": round(base + 8), "status": "BALANCED"}
        h = rnd.uniform(6.4, 9.1)
        sleep[d.isoformat()] = {"need": 8.2, "resp": round(rnd.uniform(13, 15), 1), "hours": round(h, 2), "score": round(min(98, 50 + h * 5 + rnd.uniform(-8, 6))),
                                "deep": round(h * .19, 2), "rem": round(h * .23, 2), "light": round(h * .52, 2)}
        daily[d.isoformat()] = {"rhr": round(47 + rnd.uniform(-2, 3) + fatigue / 150), "stress": rnd.randint(18, 38),
                                "bbHigh": rnd.randint(70, 100), "bbLow": rnd.randint(5, 30), "steps": rnd.randint(6000, 19000)}
    acts.sort(key=lambda x: x["start"], reverse=True)
    planned = []
    for i in range(-6, 15):
        d = TODAY + dt.timedelta(days=i)
        for sport, dist, dur, tk in plan[d.weekday()]:
            titles = {"Sim": "Sim: 10x200 m tröskel", "Cykel": "Cykel: Z2 med 3x15 min sweetspot", "Löpning": "Löpning: lugn distans Z2", "Styrka": "Styrka: core + ben"}
            planned.append({"date": d.isoformat(), "time": None, "title": titles[sport], "desc": "Uppvärmning 15 min, huvuddel enligt titel, nedvarvning 10 min.", "sport": sport, "dur": dur, "tss": round(dur / 3600 * 60)})
    weights = {(START + dt.timedelta(days=i)).isoformat(): round(64.5 - i * 0.008 + rnd.uniform(-.4, .4), 1) for i in range(0, DAYS, 3)}
    out = build(acts, daily, hrv, sleep, {"day": 12, "phase": "Follikelfas", "length": 28}, 192, 48, demo=True, weights=weights)
    out["planned"] = planned
    return out

# ---------------------------------------------------------------- kryptering
def encrypt(payload: dict, password: str) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes
    salt, iv, it = os.urandom(16), os.urandom(12), 310000
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(password.encode())
    ct = AESGCM(key).encrypt(iv, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "kdf": "PBKDF2-SHA256", "iter": it, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}

def main():
    pw = os.environ.get("DATA_PASSWORD")
    if not pw:
        log("DATA_PASSWORD saknas – lägg in den som secret i GitHub."); sys.exit(1)
    key = os.environ.get("GARMIN_API_KEY")
    if key:
        try:
            data = fetch_real(key)
        except Exception as e:  # noqa
            log(f"Kunde inte hämta från Garmin ({type(e).__name__}). Avbryter utan att skriva över sidan.")
            sys.exit(1)
    else:
        log("GARMIN_API_KEY saknas – skriver exempeldata.")
        data = demo_data()
    tp = os.environ.get("TP_ICAL_URL")
    planned = data.get("planned") or []
    if tp:
        try:
            planned = fetch_trainingpeaks(tp.strip())
        except Exception as e:  # noqa
            log(f"TrainingPeaks gick inte att hämta ({type(e).__name__}) – fortsätter utan.")
    data["planned"] = [p for p in planned if p["date"] >= (TODAY - dt.timedelta(days=7)).isoformat()]
    data["week"] = week_overview(data["activities"], planned)
    data["tp"] = bool(tp) or bool(planned) or data["demo"]
    out = os.path.join(os.path.dirname(__file__), "..", "site", "data.enc.json")
    with open(out, "w") as f:
        json.dump(encrypt(data, pw), f)
    log(f"Klart: {len(data['activities'])} pass, {len(data['series'])} dagar.")

if __name__ == "__main__":
    main()
