"""同一份实验输出驱动报告、表格与地图回放。"""

import base64
import json
import re
import math
from statistics import mean, stdev
import campus_network as net
from simulation import STUDENTS, BIKES, CAPACITY, prepare_day, simulate
from vns import (
    ROOT,
    out,
    model,
    routes,
    current,
    line,
    cycle,
    save,
    structure,
    allocations,
)

names = {"current": "现行双线", "single": "单线方案", "dual": "双线方案"}


def read(path):
    return json.loads((out / path).read_text(encoding="utf8"))


def table(headers, rows):
    head = "".join(f"<th>{v}</th>" for v in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows
    )
    return f'<div class="ledger"><table><tr>{head}</tr>{body}</table></div>'


def network():
    g = net.build_network()
    rows = []
    for mode, label in [("walk", "步行"), ("bike", "骑行"), ("bus", "摆渡")]:
        full = net.mode_network(g, mode)
        compact, terminals = net.reduce_network(g, mode)
        a, b = [
            net.terminal_distances(graph, g, mode, terminals)
            for graph in (full, compact)
        ]
        assert all(abs(i - j) < 1e-6 for x, y in zip(a, b) for i, j in zip(x, y))
        n = len(terminals)
        rows.append([label, n, f"{full.ecount()} → {compact.ecount()}", n * (n - 1)])
        save(
            f"地图/{mode}.json",
            dict(
                terminals=terminals,
                distances_m=a,
                edges=[
                    dict(
                        source=compact.vs[e.source]["name"],
                        target=compact.vs[e.target]["name"],
                        length_m=e["length_m"],
                        segments=e["original_segments"],
                    )
                    for e in compact.es
                ],
            ),
        )
    save(
        "地图/原图边.json",
        [
            dict(
                index=e.index,
                source=e["from_node"],
                target=e["to_node"],
                edge_id=e["edge_id"],
                length_m=e["length_m"],
            )
            for e in g.es
        ],
    )
    return table(["网络", "终端数", "压缩前后边数", "核对方向对数"], rows)


def replay(cases):
    grid, _, context = prepare_day(model, routes, 42)
    day = dict(
        grid=grid,
        buildings=context["buildings"],
        students=STUDENTS,
        bikes=BIKES,
        private_bikes=len(context["owners"]),
        capacity=CAPACITY,
    )
    for k, (paths, fleet) in cases.items():
        paths = tuple(map(tuple, paths))
        if k != "current":
            assert structure(paths) and (paths, tuple(fleet)) in allocations(paths)
        lines = [line(p, i) for i, p in enumerate(paths)]
        result = simulate(
            lines,
            [l["segments"] for l in lines],
            fleet,
            access=current["access"],
            **context,
        )
        title = names[k] + " · " + "＋".join(map(str, fleet)) + " 辆"
        day[k] = dict(result, title=title, network=k, lines=lines)
        save(
            "线路/" + k + ".json",
            dict(lines=lines, fleet=fleet, service=result["service"], seed=42),
        )
    return day


def strategy():
    audit = read("搜索/站点覆盖.json")
    text = f"""<div class="grid"><section class="panel wide"><h2>候选线路生成</h2><p>在站点处切分现行线路，沿最短可行道路拼接成环。去重后得到 {audit['single']} 种单线、{audit['dual']} 组双线候选。按总圈时从短到长分别取前 15 种和前 7 组，逐一测试可行配车。</p>
<details><summary>线路筛选条件</summary><p>15 辆车覆盖 17 站，双线须共站。每圈禁止同向重复行驶同一路段。仅原路折返或经青年公寓、关东桥返回时可再次经过同一站，闭合终点不另计。按时速 20 公里、每站 15 秒估算，各线班距不超过 4 分钟。</p></details>
<h2>变邻域搜索</h2><p>从初筛排名靠前的三个不同结构分别搜索 10 轮，依次尝试移动站序、增减经过次数、交换或转移站点、反转或交换片段。每轮最多尝试 1,000 次，单线最多收集 12 种新结构，双线最多 4 组。若得分改善就采纳并从第一种操作重新开始，否则切换操作。</p>"""
    text += '<details><summary>查看各站可达的下一站</summary>' + table(
        ["出发站", "下一站"], [[a, "、".join(bs)] for a, bs in audit["next_stops"].items()]
    ) + '</details>'
    if not audit["single"] and not audit["dual"]:
        return text + '<p>可行集合为空，变邻域搜索没有可用的初始线路。结论限于当前道路连接、通行方向和站点位置。</p></section></div>'
    origins = []
    rows = []
    moves = ["移站次", "增减经过", "交换或转移", "调整片段", "初始组合"]
    for n in (1, 2):
        history = read(f"搜索/{n}线迭代.json")
        review = read(f"搜索/{n}线复评.json")
        if not review:
            continue
        selected = min(
            review,
            key=lambda item: (
                mean(r["students"] for r in item[1]),
                mean(r["mean_time"] for r in item[1]),
            ),
        )[0]
        tests = read(f"搜索/{n}线初筛.json")
        index = next(i for i, (c, _) in enumerate(tests) if c == selected)
        step = next(r for r in history if r["tested"] > index)
        origin = (
            "初始组合"
            if not step["step"]
            else f"起点 {step['branch']} 第 {step['step']} 轮的{moves[step['move']]}操作"
        )
        origins.append(
            f"{n} 条线的入选方案来自{origin}，初筛当天有 {tests[index][1][0]['students']} 人迟到。"
        )
        first_days = next(days for case, days in review if case == history[-1]["best"])
        rows.append(
            [
                f"{n} 条",
                history[-1]["tested"],
                history[0]["loss"][0],
                history[-1]["loss"][0],
                f"{mean(r['students'] for r in first_days):.1f}",
                f"{min(mean(r['students'] for r in days) for _,days in review):.1f}",
            ]
        )
        text += f"<h2>{n} 条线路的搜索记录</h2>"
        if history[-1]["tested"] == history[0]["tested"]:
            text += f"<p>本组只评估了初始的 {len(tests)} 个方案。后续各轮均未产生新的合规方案，最终按多日复评结果选择。</p>"
        for branch in (1, 2, 3):
            rounds = [r for r in history if r["branch"] == branch]
            if not rounds:
                continue
            start = rounds[0]["previous"][0]
            end = rounds[-1]["local"][0]
            accepted = sum(r["parent"] != r["accepted"] for r in rounds)
            text += (
                f"<details><summary>起点 {branch} · 迟到 {start} → {end} 人 · 采纳 {accepted} 次改动</summary>"
                + table(
                    ["轮次", "操作", "候选数", "当轮最低", "本起点保留", "累计最低"],
                    [
                        [r["step"], moves[r["move"]], len(r["candidates"]),
                         r["trial"][0] if r["trial"] else "—", r["local"][0], r["loss"][0]]
                        for r in rounds
                    ],
                )
                + "</details>"
            )
    text += "<p>表中人数为初筛日迟到学生数。累计最低包含初始组合和此前所有起点。横线表示该轮未找到新的可行结构。</p>"
    text += """<h2>从初筛到复评</h2><p>初筛使用同一个教学日（23101）。每组前五名再用 5 个新教学日（23201–23205）比较日均迟到人数，平局时按平均通勤时间排序。各保留一组线路和配车，再做独立验证。单日和多日结果对应不同课表。</p>"""
    return (
        text
        + table(
            [
                "线路数",
                "初筛方案数",
                "起始最低人数",
                "搜索最低人数",
                "初筛首名复评日均",
                "入选方案复评日均",
            ],
            rows,
        )
        + "<p>"
        + "".join(origins)
        + "每轮所有候选都可参加初筛排名。即使某次改动没有替代本起点的最佳方案，也可能进入前五并在复评中入选。</p></section></div>"
    )


def results(cases, day):
    data = read("验证/逐日.json")
    assert all(
        [r["seed"] for r in rows] == list(range(24401, 24441)) for rows in data.values()
    )

    def avg(k, field):
        return mean(r[field] for r in data[k])

    if set(cases) == {"current"}:
        fields = {"students": "迟到人数", "late": "迟到人次", "mean_time": "通勤时间（分钟）", "peak_queue": "排队峰值（人）"}
        metrics = {key: avg("current", key) for key in fields}
        save("验证/汇总.json", dict(metrics={"current": metrics}, pairs=[]))
        text = '<p class="method">两类新线路均未通过覆盖检查。现行双线含重复站，仅用于对照。以下为 40 个教学日（24401–24440）的仿真日均值，每天迟到多次的学生只计一人。</p>'
        text += table(["指标", "现行双线"], [[fields[key], f"{value:,.2f}"] for key, value in metrics.items()])
        for route in day["current"]["lines"]:
            text += f'<h2>{route["name"]}</h2><p>{" → ".join(route["stops"])}</p>'
        return text

    def difference(a, b):
        delta = [x["students"] - y["students"] for x, y in zip(data[a], data[b])]
        d = mean(delta)
        half = 2.023 * stdev(delta) / math.sqrt(len(delta))
        return [
            names[a] + " 减 " + names[b],
            f"{d:.2f}",
            f"{d-half:.2f} 至 {d+half:.2f}",
            sum(x > 0 for x in delta),
        ]

    best = min(
        ("single", "dual"), key=lambda k: (avg(k, "students"), avg(k, "mean_time"))
    )
    gain = avg("current", "students") - avg(best, "students")
    text = f"""<p class="method">40 个独立教学日（24401–24440），每天三组共用相同的学生、课表、出发时刻和初始单车。每人每天迟到多次只计一人，每次迟到均计入人次。</p><section class="research"><h2>{names[best]}日均比现行少 {gain:.1f} 人迟到</h2><p>日均迟到人数从 {avg('current','students'):,.1f} 降至 {avg(best,'students'):,.1f}，降幅 {gain/avg('current','students'):.1%}。以下均为模型估计。</p></section><div class="grid"><section class="panel wide"><h2>上课通勤与排队</h2>"""
    fields = [
        ("日均迟到人数", "students"),
        ("日均迟到人次", "late"),
        ("上课通勤人次", "trips"),
        ("平均用时（分钟）", "mean_time"),
        ("第 95 百分位用时（分钟）", "p95"),
        ("平均步行（米）", "walk_m"),
        ("宿舍均时极差（分钟）", "home_gap"),
        ("全校排队峰值（人）", "peak_queue"),
    ]
    rows = [[label] + [f"{avg(k,key):,.2f}" for k in names] for label, key in fields]
    text += table(["指标", *names.values()], rows)
    pairs = [
        difference("current", "single"),
        difference("current", "dual"),
        difference("dual", "single"),
    ]
    text += (
        "<p>先按日计算，再对 40 天等权平均。宿舍均时极差是各宿舍上课通勤均值中最大值与最小值之差。排队峰值取全天各站同时候车人数之和的最大值。</p><h2>同日迟到人数之差</h2>"
        + table(["比较顺序", "均差（人）", "95% 置信区间", "后者更少的天数"], pairs)
    )
    text += "<p>逐日相减，均差上下各取 2.023 倍配对差值的标准误。区间跨零时，样本不足以区分两组的改善幅度。区间仅描述随机教学日的波动。</p></section>"
    save(
        "验证/汇总.json",
        dict(
            metrics={k: {key: avg(k, key) for _, key in fields} for k in names},
            pairs=pairs,
        ),
    )
    for k, (paths, fleet) in cases.items():
        text += f'<section class="panel wide"><h2>{day[k]["title"]}</h2>'
        service = []
        for i, p in enumerate(paths):
            stats = [r["service"][i] for r in data[k]]
            service.append(
                [
                    i + 1,
                    fleet[i],
                    f"{stats[0]['cycle_km']:.3f}",
                    f"{cycle(p)/fleet[i]:.2f}",
                    f"{mean(s['headway_min'] for s in stats):.2f}",
                    f"{mean(s['boarded'] for s in stats):.1f}",
                ]
            )
        text += table(
            [
                "线路",
                "配车",
                "单圈 km",
                "计划班距（分）",
                "仿真班距（分）",
                "日均上车人次",
            ],
            service,
        )
        for l in day[k]["lines"]:
            text += (
                f'<p class="route"><strong>{l["name"]}</strong>　'
                + " → ".join(l["stops"])
                + "</p>"
            )
        text += (
            f'<a href="#simulation" data-replay="{k}">回放{names[k]} ›</a></section>'
        )
    other = "dual" if best == "single" else "single"
    queue = min((best, other), key=lambda k: avg(k, "peak_queue"))
    text += f"""<section class="panel wide"><h2>如何选择线路</h2><p>按日均迟到人数排序，{names[best]}比{names[other]}少 {avg(other,'students')-avg(best,'students'):.2f} 人。{names[queue]}的全校日均排队峰值较低，两组相差 {abs(avg('single','peak_queue')-avg('dual','peak_queue')):.1f} 人。</p>"""
    delta = [a["students"] - b["students"] for a, b in zip(data["dual"], data["single"])]
    if abs(mean(delta)) <= 2.023 * stdev(delta) / math.sqrt(len(delta)):
        text += "<p>两组迟到人数差值的 95% 置信区间包含零，现有样本不足以判定哪种线路安排能稳定减少迟到。</p>"
    return (
        text
        + """ <p>表中班距在每条线的起点统计，同一站的不同方向和时段可能相差很大。上车人次包含返宿与换乘。</p><p>单线和双线各自搜索了有限数量的方案，两组的线路走向也有差异。结论只适用于本次入选方案。真实到课率、路口延误、车辆充电、长时间运行后的出发调整均需另行观测。</p></section></div>"""
    )


def report(page):
    sections = [
        "# 校园摆渡车线路规划",
        "北京师范大学珠海校区。保留 17 个运营站，允许必要折返，比较 15 辆车按单线和双线运行时的迟到人数与通勤时间。",
    ]
    for article in re.findall(r'<article id=".*?</article>', page, re.S):
        for tag, content in re.findall(
            r"<(h1|h2|p|summary|table)\b[^>]*>(.*?)</\1>", article, re.S
        ):
            if tag == "table":
                rows = [
                    re.findall("<t[dh]>(.*?)</t[dh]>", row)
                    for row in re.findall("<tr>(.*?)</tr>", content)
                ]
                rows.insert(1, ["---"] * len(rows[0]))
                sections.append(
                    "\n".join("| " + " | ".join(row) + " |" for row in rows)
                )
            else:
                sections.append(
                    {"h1": "## ", "h2": "### ", "summary": "#### ", "p": ""}[tag]
                    + re.sub("<[^>]+>", "", content)
                )
    sections.append(
        """## 数据来源与复现

底图采用 © OpenStreetMap contributors（ODbL 1.0），范围为东经 113.518–113.550、北纬 22.341–22.364。`data/campus.osm.gz` 为本地快照。`截图标绘.json` 保存享坐车截图标绘坐标，`共用道路匹配.json` 保存线路与道路的对应，`扩展道路.json` 使用包含首尾的路段编号区间。站位、推估楼门和通行方向存在测绘误差。通知中的京华停车场按现场反馈合并至理工楼。

`校区建模基准.json` 收录[学校简介](https://www.bnu.edu.cn/xxgk/xxjj/index.htm)、作息来源及[后勤通知](https://hqb.bnuzh.edu.cn/xwgg/xwdt/f93d8bb3a9074aed9817e520fd3a440a.htm)。人数、课程概率和车辆数使用本研究约定的场景值。

在解压目录执行 `python3 run.py` 或在 macOS 双击 `运行.command`。首次运行联网安装依赖。先检查站点覆盖，只有可行方案进入邻域搜索。搜索和验证期间复用同日出发计划，所有线路仿真从当天初始状态重新开始。

`output/地图` 保存原始路网、地点路径和分层距离。`output/搜索` 保存候选、每轮当前最优、复评及冻结方案。`output/验证` 保存逐日统计与汇总。`output/线路` 按线路给出站序和站间有向边，正号沿 GeoJSON 原方向，负号逆行。`output/发布` 保存本报告与离线网页。

地图顶部选择方案，下方时间轴覆盖全天。播放采用种子 42 的示例日。可单独切换人流、线路、可通车道路、共享单车库存与站点，选择两个地点查询路径。"""
    )
    return "\n\n".join(sections) + "\n"


def main():
    cases = read("搜索/入选方案.json")
    page = (ROOT / "map.template.html").read_text(encoding="utf8")
    day = replay(cases)
    page = (
        page.replace("__NETWORK__", network())
        .replace("__STRATEGY__", strategy())
        .replace("__RESULTS__", results(cases, day))
    )
    dest = out / "发布"
    dest.mkdir(exist_ok=True)
    (dest / "校园交通研究报告.md").write_text(report(page), encoding="utf8")
    page = page.replace(
        "__RANGES__", (ROOT / "data/扩展道路.json").read_text(encoding="utf8")
    )
    page = page.replace(
        "__EXTENSION__",
        base64.b64encode(
            (ROOT / "data/全校摆渡车通行路网预览.png").read_bytes()
        ).decode(),
    )
    for marker, obj in [
        ("__MODEL__", model),
        ("__PATHS__", routes),
        ("__SIMULATION__", day),
    ]:
        page = page.replace(
            marker,
            json.dumps(
                obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).replace("<", r"\u003c"),
        )
    (dest / "校园摆渡车地图.html").write_text(page, encoding="utf8")


if __name__ == "__main__":
    main()
