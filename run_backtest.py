from pathlib import Path
import json
from vkco_engine import run_from_files
root=Path(__file__).resolve().parent
result=run_from_files(root,root/"reports"/"latest_intrabar")
print(json.dumps(result,ensure_ascii=False,indent=2))
