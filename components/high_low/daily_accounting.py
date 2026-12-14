import json
from datetime import datetime, timedelta
from holodori.storage import write_json

ENTRY_COST = 50
DAY_START_HOUR = 4


def record_day(now=None):
    now = datetime.now() if now is None else now
    return (now - timedelta(hours=DAY_START_HOUR)).date().isoformat()


def empty_record(day=None):
    return dict(date=record_day() if day is None else day, day_start_hour=DAY_START_HOUR,
                coins=0, fails=0, wins=0, wins_complete=True,
                phased_stage=0, phased_adaptive=False, profit_baseline=0)


def normalize_record(data, today=None, now=None):
    now = datetime.now() if now is None else now
    today = record_day(now) if today is None else today
    if not isinstance(data, dict):
        raise ValueError('Invalid saved daily record')
    saved_day = data.get('date')
    if (data.get('day_start_hour') != DAY_START_HOUR and now.hour < DAY_START_HOUR
            and saved_day == now.date().isoformat()):
        saved_day = record_day(now)
    if saved_day != today:
        return empty_record(today)
    return dict(data, date=today, day_start_hour=DAY_START_HOUR)


def read_record(path, today=None, now=None):
    now = datetime.now() if now is None else now
    today = record_day(now) if today is None else today
    if not path.exists():
        return empty_record(today)
    data = json.loads(path.read_text(encoding='utf-8'))
    return normalize_record(data, today, now)


def write_record(path, data):
    write_json(path, data)


def _parse_wins(data):
    wins = data.get('wins', 0)
    if type(wins) is not int or wins < 0:
        raise ValueError('Invalid saved win count')
    complete = data.get('wins_complete', 'wins' in data or data.get('coins', 0) == 0)
    if type(complete) is not bool:
        raise ValueError('Invalid saved accounting completeness')
    return wins, complete


def _parse_stage(data):
    stage = data.get('phased_stage', 0)
    if type(stage) is not int or not 0 <= stage <= 3:
        raise ValueError('保存的策略阶段无效，请检查 daily_coins.json')
    return stage


def _parse_profit_baseline(data):
    baseline = data.get('profit_baseline', 0)
    if type(baseline) is not int or baseline < 0:
        raise ValueError('Invalid saved profit baseline')
    return baseline


def _parse_phased_adaptive(data):
    adaptive = data.get('phased_adaptive', False)
    if type(adaptive) is not bool:
        raise ValueError('Invalid saved strategy mode')
    return adaptive


def parse_daily_state(data):
    wins, complete = _parse_wins(data)
    return dict(
        coins=data.get('coins', 0),
        fails=data.get('fails', 0),
        wins=wins,
        wins_complete=complete,
        phased_stage=_parse_stage(data),
        phased_adaptive=_parse_phased_adaptive(data),
        profit_baseline=_parse_profit_baseline(data),
    )


def load_wins(path, today=None):
    return _parse_wins(read_record(path, today))


def load_profit_baseline(path, today=None):
    return _parse_profit_baseline(read_record(path, today))


def load_phased_adaptive(path, today=None):
    return _parse_phased_adaptive(read_record(path, today))


def net_profit(coins, fails, wins, complete=True, baseline=0):
    return (coins - baseline) - ENTRY_COST * (fails + wins) if complete else None
