"""Runtime switches preserve evidence when new collection/research is disabled."""
import json
from pathlib import Path

DEFAULTS={'minute_capture':True,'minute_collection':True,'review_ui':True,'observation_plans':True,'execution_research':True,'research_pipeline':True,
          'minute_budget_bytes':20*1024**3,'minimum_free_bytes':2*1024**3,'archive_hot_days':90}
PATH=Path(__file__).resolve().parents[1]/'.runtime'/'stock-research-settings.json'


def settings(path=None):
    path=Path(path) if path else PATH
    try:value=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except (OSError,ValueError):return {**DEFAULTS,**{k:False for k,v in DEFAULTS.items() if isinstance(v,bool)},'configuration_status':'invalid'}
    result=dict(DEFAULTS)
    for key,default in DEFAULTS.items():
        if key not in value:continue
        if isinstance(default,bool):result[key]=value[key] if isinstance(value[key],bool) else False
        elif isinstance(value[key],int) and not isinstance(value[key],bool) and value[key]>0:result[key]=value[key]
    result['configuration_status']='available';return result


def enabled(name):return settings().get(name) is True
