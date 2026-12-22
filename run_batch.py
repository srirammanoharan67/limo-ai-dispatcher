"""Usage: python run_batch.py [requests.jsonl] [output/decisions.jsonl]
Runs every request through the engine and writes one decision per line."""
import json
import sys
from pathlib import Path

from app.engine import decide
from app.llm import get_llm

src = sys.argv[1] if len(sys.argv) > 1 else "data/requests_eval.jsonl"
dst = sys.argv[2] if len(sys.argv) > 2 else "output/decisions.jsonl"
Path(dst).parent.mkdir(parents=True, exist_ok=True)
llm = get_llm()
n = 0
with open(src, encoding="utf-8") as f, open(dst, "w", encoding="utf-8") as out:
    for line in f:
        if line.strip():
            out.write(json.dumps(decide(json.loads(line), llm=llm), default=str) + "\n")
            n += 1
print(f"wrote {n} decisions to {dst}" + (" (LLM assist on)" if llm else " (rules only)"))
