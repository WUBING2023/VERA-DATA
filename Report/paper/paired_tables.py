"""Typeset the archived DAB and BIRD paired outcomes, preserving run identities."""
from argparse import ArgumentParser
from recalculate import HERE, read, run


def make_table():
    data = run()
    df = data["dab"]["regraded"]
    bp = read(HERE/"paired.json")["bird"]
    bird = data["bird"]["reused_candidates"]
    names = ("Calif. schools", "Card games", "Codebase", "Debit card", "EU football",
             "Financial", "Formula 1", "Student club", "Superhero", "Thrombosis", "Toxicology")
    ids = ("california_schools", "card_games", "codebase_community", "debit_card_specializing",
           "european_football_2", "financial", "formula_1", "student_club", "superhero",
           "thrombosis_prediction", "toxicology")
    short = {"DataGallery + semantic layer": "DataGallery + SL", "Phoenix-CLI tuned v9": "Phoenix v9",
             "Scout v2 (OceanBase Lab)": "Scout v2", "DUO v2": "DUO v2", "DUO v3": "DUO v3",
             "DataSwarm GLM-5.3": "DataSwarm", "PromptQL Claude Fable 5.2": "PromptQL / Fable",
             "PromptQL GPT-6.2 Astra": "PromptQL / Astra"}
    out = [r"""\begin{minipage}{\textwidth}\centering
\captionof{table}{\textbf{\bi{Regraded public answers and local generation.}{公开答案重评与本地生成对照。}}
\bi{(a) Each row covers 270 answers. Links identify the original pull request. Listed and unlisted results are separated. Only the local review build is ours. SL denotes semantic layer. (b) Counts on each BIRD database. V, C, A, S denote our raw two-candidate generator, the CHESS, AskData and SchemaGate ports. Pool is our later selector using prior candidates. A star marks the six byte-identical databases.}{左侧每行 270 次，编号可打开作者提交。SL 为语义层。最后一行是本文主报告版本。右侧为逐库正确题数。V 为本文原始双候选，C、A、S 依次为 CHESS、AskData、SchemaGate 迁移版。末列为复用候选的后续选择器。星号标明四方生成库均与评分库逐字节相同的六个数据库。}}
\label{tab:audit}\dense
\begin{minipage}[t]{.48\linewidth}
\textsf{\textbf{a\quad DataAgentBench}}\par\vspace{4pt}
\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lrrr@{}}
\toprule
\bi{Method}{方法} & PR & \bi{Passed}{通过数} & Pass@1 (\%)\\
\midrule
\multicolumn{4}{@{}l}{\textit{\bi{Listed on 23 Dec}{已收录的公开配置}}}\\
"""]
    for listed in (True, False):
        if not listed:
            out.append(r"""\midrule
\multicolumn{4}{@{}l}{\textit{\bi{No listed score for these versions}{以下版本未收录}}}\\
""")
        rows = [r for r in df if bool(r["listed_row"]) == listed]
        for r in sorted(rows, key=lambda v: -v["macro_pct"]):
            pr = str(r["pr"])
            url = r"\href{https://github.com/ucbepic/DataAgentBench/pull/"+pr+"}{"+pr+"}"
            out.append(f'{short[r["system"]]} & {url} & {r["passed"]} & {r["macro_pct"]:.2f}'+r"\\"+"\n")
    local = data["dab"]["reviewed"]
    out.append(r"\midrule"+"\n"+r"\rowcolor{Soft}\VD{} \bi{(local)}{（本地）} & --- & "
               +str(local["passed"])+f' & {local["score_pct"]:.2f}'+r"""\\
\bottomrule
\end{tabular*}
\end{minipage}\hfill
\begin{minipage}[t]{.487\linewidth}
\textsf{\textbf{b\quad BIRD-SQL}\quad Dev 20251106}\par\vspace{4pt}
\setlength{\tabcolsep}{2pt}
\begin{tabular*}{\linewidth}{@{\extracolsep{\fill}}lrrrrrr@{}}
\toprule
\bi{Database}{数据库} & $n$ & V & C & A & S & \bi{Pool}{选优}\\
\midrule
""")
    sums = [0]*6
    for key, label in zip(ids, names, strict=True):
        total, same, *values = bp["by_db"][key][:6]
        cols = [total, *values, bird["by_database"][key][0]]
        sums = [a+b for a,b in zip(sums, cols)]
        out.append(label+(r"$^{*}$" if same else "")+" & "+" & ".join(map(str, cols))+r"\\"+"\n")
    out.append(r"\midrule"+"\n"+r"\rowcolor{Soft}\bi{All}{合计} & "+" & ".join(map(str,sums))
               +r"""\\
\bottomrule
\end{tabular*}
\end{minipage}
\end{minipage}
""")
    return "".join(out)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = make_table()
    path = HERE / "tab-audit.tex"
    if args.check:
        if path.read_text(encoding="utf-8") != content:
            raise SystemExit("Archived evidence and appendix differ")
        print("DAB and BIRD appendix verified.")
    else:
        path.write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
