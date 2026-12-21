# 校园摆渡车线路规划

直接打开 [地图和全天回放](output/发布/校园摆渡车地图.html) 或阅读 [研究报告](output/发布/校园交通研究报告.md)。随包结果可离线查看。

## 潮汐与韧性扩展

下载 [完整合并网页](output/发布/campus_integrated.zip) 后解压，双击其中的 HTML 离线打开，在顶部选择“潮汐韧性”。也可单独打开 [潮汐回放](output/潮汐韧性/campus_tidal_merged.html)，查看 [配对结果](output/潮汐韧性/实验与合并说明.md) 和 [逐日数据](output/潮汐韧性/paired_days.csv)。

沿用原验证集的 40 个教学日和冻结线路。新增调运及单站暂停情景共用同日出发计划。示例日 42 仅用于回放。调运距离按步行路网估计，实际通车条件、装卸时间和需求阈值仍待现场核实。原方案默认不开启调运。

在本目录使用原项目的 Python 环境，完成下方原实验或保留仓库随附结果后，运行以下命令更新扩展和合并网页。

```bash
python tidal/run.py --workers 4
python tidal/verify.py
python tidal/integrate.py
python tidal/bundle.py
```

若重新生成线路或验证数据，请同时重跑上述四步。最后一步生成单文件网页。更新分发包时用该网页重新打包 campus_integrated.zip。原发布页接入后依赖相邻的潮汐韧性目录。仅分发一个文件时请选 campus_integrated.html。

## 一键复现

解压后，macOS 双击 `运行.command`。也可在本目录运行 `python3 run.py`，Windows 使用 `py -3.11 run.py`。使用 Python 3.9–3.12，需具备 venv 和 pip。首次运行联网安装固定依赖，地图、需求及线路数据均从本地读取。脚本创建独立 `.venv`，最多并行 6 个进程。请等待终端打印已生成的目录。重新运行覆盖同名结果。

同一线路每圈禁止同向重复行驶同一路段。允许到站原路折返，或沿现行青年公寓、关东桥单向支路返回。每站最多经过两次，闭合终点不另计。`output/搜索/站点覆盖.json` 记录各站可达的下一站和初始结构数量。

## 输入与计算

- `data/` 包含校园 OSM 原始快照、截图标绘坐标、线迹与道路匹配、扩展道路编号、作息与运营基准、网页预览图。截图已数字化，复现无需微信文件。地图来源为 © OpenStreetMap contributors，ODbL 1.0。
- `build_map.py` 和 `routing.py` 从快照、标绘与匹配数据构造地物、楼门、站点、路段及最短路径。`campus_network.py` 使用 igraph 构建三层网络并压缩校验。
- `simulation.py` 按教学日生成学生及课表，执行借还车、步行、排队和车辆事件。`vns.py` 生成初始线路、进行变邻域搜索、复评并独立验证。`publish.py` 使用同一批数据和 `map.template.html` 制作报告和地图。

## 输出

| 目录 | 内容 |
| --- | --- |
| `output/地图` | GeoJSON、地点间路径 CSV、原图边和各层压缩网络。压缩边的 segments 为原图边索引和方向，索引从 0 开始。地点 CSV 的摆渡字段为建图阶段路径，正式班车站序见线路目录。 |
| `output/搜索` | 每组初筛、迭代、复评与入选文件。迭代按起点 branch、轮次 step 记录，trial 是当轮候选最低得分，local 是本起点保留得分，loss 是累计最低得分。得分依次为迟到人数、平均通勤分钟数。added 仅统计首次仿真的方案，candidates 包含跨起点复用的方案。候选由各线路有向边序列及配车数组组成，路段编号对应 GeoJSON 的 edge_id。 |
| `output/验证` | `逐日.csv`、`逐日.json` 及 `汇总.json`。current、single、dual 依次表示现行、搜索单线、搜索双线。students 为去重迟到学生数，late 为迟到人次，trips 为上课通勤人次，mean_time、p95、mean_wait、home_gap 单位为分钟，walk_m 单位为米，peak_queue 为全校峰值候车人数。 |
| `output/线路` | 每条线路的站序、站间有向路段、车辆分配与示例日运营统计。 |
| `output/发布` | 离线 HTML 与 Markdown 报告。 |

搜索和验证分别使用不同教学日。运行环境可能影响浮点运算和等长路径的选择。地图使用经纬度近似投影，楼门及允许通车范围按模型输入确定。现场运营前需复核。历史算法试验与早期网页均不参与复现。
