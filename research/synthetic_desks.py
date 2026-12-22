"""Build an independent, fictional editing exercise, with no input records.

The four desks and style definitions are the entire input. Consumers must
keep the exercise separate from production data and from official scores.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from nexus.bench.model import Metered

TOPICS = {
    "Business": ("foreign exchange, bond auctions, trade and commodity markets",
                 "retail, consumer spending, quarterly earnings, mergers and interest rates",
                 "energy prices, airlines, factories and corporate strategy",
                 "finance, employment, banking and labor disputes",
                 "regulators, insurance, accounting and cross-border equities"),
    "World": ("peace talks, military deployments, treaty disputes and armed conflict",
              "elections, protests and court cases in several countries",
              "storms, earthquakes, public safety and emergency response",
              "diplomacy, domestic legislation and international security",
              "human rights, refugees and political developments"),
    "Sports": ("international soccer, rugby, cricket and baseball",
               "tennis, athletics, gymnastics, swimming and cycling",
               "tournaments, coaching, roster changes and league trades",
               "hockey, auto racing, golf, boxing and basketball",
               "athlete milestones, titles, sports injuries and suspensions"),
    "Science/Technology": ("biology, clinical research, geosciences, astronomy and space exploration",
                           "software releases, operating systems, search engines and internet security",
                           "consumer electronics, telecom networks, digital media and chip design",
                           "research in physics, chemistry, ecology, genetics and archaeology",
                           "computer engineering, web services, privacy and personal devices"),
}
STYLE = ("plain international wire", "economical regional daily", "terse specialist news bulletin",
         "concise morning digest", "short news briefs in an evening paper")


def exercise(i, section):
    return [
        dict(role="system",content=(
            'Write original fictional English wire news. Do not quote a real story or mimic any particular '
            'publisher. No actual time stamps, bylines, publication names, tags or section names. Avoid stock '
            'phrases. Use varied lead verbs, subjects, locations and vocabulary. Return a JSON object only, '
            'in the form {"items":[["short headline","one sentence of context"],...]} .')),
        dict(role="user",content=(
            f"Compose exactly 24 different reports for the {section} desk. Cover a variety of events: "
            f"{TOPICS[section][i]}. Style: {STYLE[i]}. Headlines should be 5-10 words, and leads should be "
            "15-28 words. Imagined events in a newspaper archive between 1995 and 2012. Invent companies, "
            "club names and people. Include different countries. Do not just restate the headline in the lead."))]


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    args.out.mkdir(exist_ok=False,parents=True)
    client=Metered(SimpleNamespace(live=True,out=args.out,max_calls=20))
    unique=set()
    with (args.out/"fiction.jsonl").open("x",encoding="utf-8") as out:
        for i in range(len(STYLE)):
            for section in TOPICS:
                raw,end=client.request(exercise(i,section),task=f"desk-{section}-{i}",tokens=2120,structured=True)
                if end!="stop":
                    print(i,section,end,flush=True)
                    continue
                try:
                    records=json.loads(raw)["items"]
                except (KeyError,TypeError,ValueError):
                    print(i,section,"invalid",flush=True)
                    continue
                accepted=0
                for pair in records[:24]:
                    if not isinstance(pair,list) or len(pair)!=2:continue
                    if any(not isinstance(s,str) or not s or len(s)>360 or '\n' in s for s in pair):continue
                    title,lead=pair
                    if not (3<=len(title.split())<=16 and 9<=len(lead.split())<=40) or title.lower() in unique:continue
                    unique.add(title.lower())
                    out.write(json.dumps(dict(headline=title,lead=lead,desk=section,fold=i),ensure_ascii=False)+'\n')
                    accepted+=1
                out.flush()
                print(i,section,accepted,flush=True)
    summary=dict(client.summary(),rows=len(unique),sha256=sha256((args.out/"fiction.jsonl").read_bytes()).hexdigest())
    (args.out/"meter.json").write_text(json.dumps(summary,indent=2),encoding="utf8")
    print(summary)


if __name__=="__main__":
    main()
