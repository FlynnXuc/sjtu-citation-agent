"""从保存的运行记录播放案例，无网络请求。"""
import argparse
import json
from pathlib import Path

folder = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("evidence", nargs="?", default="E09", help="证据编号，默认 E09")
args = parser.parse_args()
run = folder / "run_original"
read = lambda filename: json.loads((run / filename).read_text(encoding="utf-8"))
config = read("input.json")
records = {r["id"]:r for r in read("evidence.json")}
row = records.get(args.evidence.upper())
if row is None:
    parser.error("证据编号不存在")
selection = {w["id"]:w for w in read("selection.json")["selected"]}
events = [json.loads(line) for line in (run/"trace.jsonl").read_text(encoding="utf-8").splitlines()]
print(f'{config["scholar"]["institution"]} {config["scholar"]["name"]}')
print(f'代表作  {selection[row["target"]]["title"]}')
print(f'后续论文  {row["id"]} {row["title"]}\n')
for event in events:
    if event.get("evidence") != row["id"]:
        continue
    if event["event"] == "try_other_public_version":
        print(f'版本失败  {event["reason"]} / {event["url"]}')
    if event["event"] == "expand_context":
        print(f'初读命中 {event["first_two_page_hits"]} 处  {event["reason"]}')
        print(f'后续动作  {event["action"]}')
    if event["event"] == "verify_citing_authors":
        for person in event["matches"]:
            print(f'作者身份  {person["name"]} / {person["role"]}')
            print(person["url"])
print(f'原始判定  {row["status"]} / {row["intent"]}')
if row["hits"]:
    hit = row["hits"][0]
    print(f'原始短引  {hit["quote"]}')
    print(f'所读版本  {row["version"]}#page={hit["page"]}')
review = next((r for r in json.loads((folder / "review.json").read_text(encoding="utf-8"))
               if r["id"] == row["id"]),None)
if review:
    print(f'单独复核  {review["label"]}。{review["reason"]}')
    print(review["link"])
