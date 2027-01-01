# edem-deck-editor

[English](README.md)

在命令行里批量修改 Altair EDEM 2020–2022.2 仿真 deck，不用打开 GUI，也不依赖前处理 API。
支持单工况精修、只读体检、命令行替换 STL/STEP 几何网格、把非零帧导入的几何提回 0 秒母版、模板导出，以及从 CSV 或 Excel 矩阵直接派生整批 0 秒工况和求解队列。
单文件修改默认先备份；批量模式只从母版克隆到新目录，不改原始文件。

## 解决什么问题

- **参数扫描靠手点太耗时。** 做 30 组休止角标定、转速扫描或粒径对比，传统流程要在 EDEM GUI 里重复打开、改参、另存 30 遍。本工具用一张表一次生成全部工况和排队脚本。
- **换设备尺寸不用回 GUI 重建母版。** 改完衬板、端盖或筒体尺寸后，通常得重新打开界面导入几何、核对偏移和仿真域。本工具直接在命令行替换已有母版里的 STL/STEP 网格，同步归位初始变换，并防止清理历史帧时误删非零帧导入的新几何。
- **手动复制改参容易漏改或失配。** 漏改一个摩擦系数、忘了把停用工厂设成 `enabled=0`，或者没同步单球质量与步长，往往跑完计算才发现结果作废。本工具在写入前校验数值、存在性和文件名，并自动联动相关物理量。
- **无图形界面服务器改不了参数。** Linux HPC 集群通常没有 GUI 可点，自带的 `edempy`（2022.2 及更早版本）又只有后处理只读接口。本工具只靠 `h5py` 和 `numpy`，在无头环境里也能直接改参并产出 `run_batch_edem.sh`。
- **大模型逐条改工况容易漂移。** 比起把几十组参数拆成多轮 MCP 工具调用，一份薄 `SKILL.md` 加上声明式表格和本地 CLI 可以在一秒内跑完，结果完全可复现。

## 安装与常用流程

### 环境要求

- Python 3.8+
- 必需依赖：`h5py`、`numpy`
- 可选依赖：`openpyxl`（仅读取 `.xlsx` / `.xlsm` 矩阵时需要，读 `.csv` / `.tsv` 不需要）；`build123d` / `OCP`（仅替换 `.step` / `.stp` 几何时需要，读 `.stl` 仅需 `numpy`）
- 求解依赖：本工具从不启动 GUI；真正运行求解仍需本地已授权的 Altair EDEM（2020–2022.2）

### 安装依赖

```bash
pip install h5py numpy
# 可选：读取 .xlsx 矩阵时再装
pip install openpyxl
# 可选：读取 .step/.stp 几何替换时再装
pip install build123d
```

如希望生成的队列脚本自动指向求解器，设置一次 `EDEM_BIN`：

```powershell
# Windows PowerShell
$env:EDEM_BIN = Join-Path $env:ProgramFiles "Altair\2022.1\EDEM\bin\edem.exe"
```

```bash
# Linux / HPC
export EDEM_BIN="/opt/altair/2022.1/edem/bin/edem"
```

### 无 EDEM 试跑 Demo

无需安装 EDEM，直接生成合成母版、派生 3 组 CSV 工况并回读校验 HDF5 与 `.dfg`：

```bash
python examples/run_demo_without_edem.py
```

传 `--out-dir ./demo_out` 可保留生成的 deck 与队列脚本。

### 最小可用流程

1. 只读查看母版参数、文件版本和潜在重绑告警：

```bash
python scripts/edem_set_param.py ./cases/template.dem --list
```

2. 按母版结构导出起始 CSV 矩阵，填好要扫的列：

```bash
python scripts/edem_set_param.py ./cases/template.dem --export-template-csv ./cases/matrix.csv
```

预期输出：`[OK] 已根据 deck 导出通用参数矩阵模板: ./cases/matrix.csv (N 列)`。

3. 先 `--dry-run` 预演解析结果，确认无误再生成 0 秒工况与队列脚本：

```bash
python scripts/edem_batch.py \
    --template ./cases/template.dem \
    --matrix ./cases/matrix.csv \
    --out-dir ./cases/batch \
    --dry-run

python scripts/edem_batch.py \
    --template ./cases/template.dem \
    --matrix ./cases/matrix.csv \
    --out-dir ./cases/batch \
    --shell both
```

预期输出：预演打印每组工况的 `[DRY]` 参数摘要且不写磁盘；正式运行在 `./cases/batch/<case_id>/` 下生成干净 0 秒 deck，并写出 `run_batch_edem.ps1` 与 `run_batch_edem.sh`。

### 修改单个工况

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --geometry Drum --rpm 40 --clockwise \
    --diameter-mm 18 --radius-material Ore \
    --factory-mass "Feed_Factory=5.0" --fill-duration 1.0 \
    --interaction-sf "Ore~Wall=0.45" --interaction-rf "Ore~Wall=0.05" \
    --timestep 5e-6
```

单文件模式默认原地修改，改前会把 `.dem`、`0.h5` 和 `.dfg`（使用 `--promote-creator-frame` 时连同源分片）备份到 `<deck 目录>/_edem_backup/<deck>_<时间戳>/`。传 `--no-backup` 可跳过备份。

### 命令行替换几何（`.stl` / `.step`）

无需打开 EDEM GUI，直接替换已校准母版中的几何三角网：

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --replace-geometry "Drum=./cad/drum_merged.step" \
    --geom-units mm --mesh-tol 0.5 --mesh-angle 0.2618 \
    --periodic z=0 --reset-zero
```

预期输出：打印 `[OK]` 摘要，包含顶点数与三角面数、水密状态、表面积、体积、新分配的全局 ID 区间以及 `Domain` 是否外扩。若现有工厂包围盒超出或距新网格不足 `1 mm`，会打印 `[WARN]` 提醒（不自动移动工厂）。

多体 STEP 可用 `file.step#SolidName` 指定单个命名实体；不加 `#SolidName` 时逐体独立焊接与校验法线后再拼接，避免贴合面触发假非流形冲突。多旋转体同步改速可传 `--geometry ALL`（`edem_set_param.py` 与 `edem_batch.py` 均支持），或在矩阵表头写 `rpm:ALL`。

若曾在 EDEM GUI 的非零帧 `N > 0` 导入新几何，直接 `--reset-zero` 会自动拦截并提示改用提升命令：

```bash
python scripts/edem_set_param.py ./cases/case.dem \
    --promote-creator-frame 600 --rpm 40 --clockwise --periodic z=0
```

### 矩阵列名与示例

除 `case_id` 外，其余列按需填写：

- 标识：`case_id`（必填）、`case_type` 或 `notes`（可选）
- 运动学：`rpm` / `rpm:<几何>`（支持 `rpm:ALL`）、`speed_rad` / `speed_rad:<几何>`（支持 `speed_rad:ALL`）、`kin:<几何>:<属性>`
- 颗粒尺寸：`d_mm:<目标>`、`r_m:<目标>`、`scale:<目标>`（空白或 `<= 0` 自动跳过）
- 工厂：`count:<工厂>`、`mass_kg:<工厂>`、`rate:<工厂>`、`fill_duration_s`
- 材料与接触：`density:<材料>`、`shear:<材料>`、`poisson:<材料>`、`interaction:<A~B>`、`e:<A~B>`、`sf:<A~B>`、`rf:<A~B>`
- 域与求解器：`periodic_x`、`periodic_y`、`periodic_z`、`gravity`、`timestep_s`、`timestep_us`、`cell_size_m`、`sim_time_s`、`save_interval_s`、`track_collisions`、`threads`

开箱即用的示例矩阵：

- [`examples/contact_calibration.csv`](examples/contact_calibration.csv)：摩擦系数和恢复系数标定扫描
- [`examples/single_species_sweep.csv`](examples/single_species_sweep.csv)：单物种转速、粒径与给料质量扫描
- [`examples/cases.example.csv`](examples/cases.example.csv)：双介质磨机矩阵（含单介质 `count=0` 验证行）
- [`examples/run_demo_without_edem.py`](examples/run_demo_without_edem.py)：无 EDEM 安装的合成母版一键试跑脚本

旧入口 `scripts/edem_batch_from_xlsx.py` 和旧版双介质中英文表头继续可用。

## 功能总览

| 能力 | 典型入口 / 列名 | 安全与联动规则 |
|---|---|---|
| 体检与模板导出 | `--list`、`--list-models`、`--export-template-csv` | 只读检查 `file_version`、运动学、重绑风险与 `.dfg`；导出准确列名模板 |
| 几何替换 | `--replace-geometry`、`--geom-units`、`--mesh-tol`、`--mesh-angle`、`--no-auto-domain` | 自动焊接顶点与外法线自纠，分配无冲突 ID，定点归零目标 t=0 变换（保留工厂偏移），域只扩不缩并报警工厂越界 |
| 非零帧守卫与提升 | `--reset-zero`、`--promote-creator-frame N`、`--force-discard-creator-frames` | 清分片前按几何/域指纹扫描 `1..N.h5` 防误删；可将非零帧 `CreatorData/N` 提回 `0.h5` 并归零 |
| 旋转与通用运动学 | `--rpm`、`--speed`、`--geometry`、`--clockwise`、`--kinematic-attr` | 多转动件必须指定 `--geometry`（或 `--geometry ALL` 同步改全部）；修改任意属性时保留原 HDF5 dtype |
| 颗粒缩放与质量惯量 | `--radius`、`--diameter-mm`、`--scale`、`--radius-material` | 单球按密度重算体积、质量与惯量；多球等比缩放子球半径与 `pos` |
| 工厂控制 | `--ball-count`、`--factory-mass`、`--factory-rate`、`--fill-duration` | 填 `0` 自动置 `enabled=0` 安全停用；负数直接报错 |
| 材料与接触参数 | `--material-*`、`--interaction`、`--interaction-e/-sf/-rf` | 改密度自动同步单球质量与惯量；支持 `A~B` 双向匹配与单项覆盖 |
| 域、重力与物理模型 | `--periodic`、`--gravity`、`--model-enable`、`--model-disable` | 未显式传参或未建列时保留母版原值，不静默改动 |
| 求解器与批量队列 | `--timestep`、`--cell-size`、`--sim-time`、`--shell`、`--gpu` | `num timesteps` 归 `1`；默认 `--grid-factor 2.5`，自定义 `cell_size_m` 时省略 `-g` |

## 常见报错

- **`找不到数据文件: ..._data/0.h5`**：只复制了 `.dem` 没复制同名 `_data` 文件夹，或改了前缀。请确保 `<name>.dem` 与 `<name>_data/0.h5` 同名同目录。
- **`无法读取 HDF5 文件` / `缺少 'CreatorData/0'`**：文件损坏、传输截断，或正被 EDEM 占用。关闭占用进程后重试；已损坏则从 `_edem_backup/` 恢复。
- **`读取 .xlsx 需要 openpyxl`**：当前环境只装了 `h5py` 和 `numpy`。运行 `pip install openpyxl`，或把表格另存为 UTF-8 `.csv`。
- **`Excel 文件中找不到工作表`**：`--sheet` 名称拼写错误。对照报错列出的可用工作表名修正，或去掉 `--sheet` 使用活动表。
- **`检测到多个 Linear Rotation 几何`**：场景中有多个转动件且未指定目标。先 `--list` 查几何名，再传 `--geometry <名称>`、`--geometry ALL` 或在表头写 `rpm:<名称>` / `rpm:ALL`。
- **`读取 .step/.stp 需要可选依赖 build123d / OCP`**：当前环境只装了 `h5py` 和 `numpy`。运行 `pip install build123d`，或先将模型导出为 `.stl`。
- **`--reset-zero` 提示检测到非零帧中的 `CreatorData/N`**：某历史分片包含比 `0.h5` 更新的几何或仿真域。改用 `--promote-creator-frame N` 提回新几何，或确认要丢弃时加 `--force-discard-creator-frames`。
- **`--replace-geometry 拒绝直接覆盖多帧 deck`**：当前 `num timesteps > 1` 或存在 `1..N.h5` 分片。联用 `--reset-zero`，或先用 `--promote-creator-frame N` 提升非零帧几何。
- **`未识别到 case_id` / `未识别到任何有效参数列`**：表头不在第一行，或列名有拼写错误。用 `--header-row` 与 `--data-start-row` 指定行号，并核对 `[WARN]` 提示。

## 实测基准

纯 Python 基准套件基于合成 EDEM 2022.1 deck 运行（`Windows`、`AMD64`、20 核、Python `3.13.9`，重复 3 次）。
本基准仅测 HDF5 deck 读写、CSV/XLSX 批量派生和 STL 网格预处理。
它不调用商业 Altair EDEM 求解器，不启动 GUI，也不测可选 `.step`/`.stp` 网格化。

| 指标 | 结果 |
|---|---|
| 正向检查通过 | `7/7`（跳过 `0`） |
| 负向边界拦截通过 | `11/11`（受监控原文件 SHA-256 未变：`10/10`） |
| 单工况改参（密度联动、接触、周期边界） | 中位数 `18.049 ms`（进程内） |
| 20 算例 CSV 批量生成 | 中位数 `0.378 s`（`52.91 cases/s`，回读 `20/20`） |
| 20 算例 XLSX 批量生成（旧中文表头） | 中位数 `0.9032 s`（`22.14 cases/s`，子进程，回读 `20/20`） |
| 100 算例 CSV 批量扫描 | 中位数 `1.7395 s`（`57.49 cases/s`，回读 `100/100`） |
| STL 焊接与法向纠正 / 几何替换 | 中位数 `1.524 ms` / `22.317 ms` |

完整结果与负向边界明细见 [benchmarks/REPORT.md](benchmarks/REPORT.md)。

本地复现：

```bash
python benchmarks/run_bench.py
```

## 工作机制与边界

### 上手前常见问题

- **没装 EDEM 能不能跑 Demo 和测试？** 可以。`examples/run_demo_without_edem.py`、`benchmarks/run_bench.py` 与 `pytest` 均使用合成 HDF5 deck，无需 EDEM；运行生成的求解队列仍需授权版 Altair EDEM。
- **批处理会不会改坏母版？** 不会。`edem_batch.py` 只向 `--out-dir/<case_id>/` 克隆派生，不改母版；非法输入也会非零退出且保持母版 SHA-256 不变。
- **单工况改参能回滚吗？** 可以。默认写入前会把 `.dem`、`0.h5` 和 `.dfg` 备份到 `_edem_backup/`，除非显式传 `--no-backup`。

### 底层读写机制

- **为什么不直接用 `edempy`？** EDEM 2022.2 及更早版本自带的 `edempy`（2022.1 上是 `0.2.0`）只有后处理只读接口，且在 `numpy >= 2.0` 下会因 `numpy.string_` 移除而无法导入。若你使用 EDEM 2022.3 及更新版本，建议优先用官方 `Deck(..., mode='w')` API。
- **直接写原生文件。** 本工具用 `h5py` 与 `numpy` 直接修改 `_data/0.h5` 中的 `CreatorData/0`。覆盖 `GeometryGroups/*/Kinematics/*`、`ParticleTypes/*/spheres`、`Factories/*`、`Materials`、`Interactions`、`Domain` 和 `PhysicsModels/*/order`。同时更新同名 `.dfg` 的 `PROCESSOR:GENERAL:*` 与 `PROCESSOR:WRITE:*`。
- **几何替换与变换同步。** 替换网格时更新 `CreatorData/0` 中的几何数据集，并仅重置目标几何的 `TimestepData/0` 变换（`global transform`、`simulation transform`、`force torque`、`size`）。未改动工厂的变换矩阵和同名 `.dfg` 保持不变。
- **单球与多球属性。** 单球改尺寸或密度时会重算 `raw volume`、`raw mass`、`raw inertia` 并置 `auto properties=1`。多球缩放会同步更新子球半径与局域 `pos`，但重叠球团的真实质量惯量需在求解时加 `--particle-properties`（生成队列已默认附加）。
- **退出码与错误处理。** 成功返回 `0`；参数校验、文件缺失、HDF5 损坏、表头或数值非法均在 stderr 打印 `[ERROR]` 与处理提示并返回 `1`，不抛裸 Traceback。`argparse` 选项错误返回 `2`。

### 已知限制

- 实测基线为 **EDEM 2022.1**（HDF5 `file version = 2622234`，`.dfg` `file-version = 30.0.3`）。`--list` 会报告 `file_version` 并提醒未实测版本。
- `--replace-geometry` 针对已有校准母版替换网格，不支持从零生成 `.dem` 与 `.dfg`。若新几何缩小后裁剪到工厂，仅打印 `[WARN]` 提醒，不自动移动工厂。
- 暂不支持多面体顶点网格缩放。
- JKR、Bonding V2、液桥等扩展接触模型参数存放在独立插件组中，不在基础 `Interactions` 表内，暂不支持。
- `.dem`、`0.h5` 和 `.dfg` 键名属于 Altair 内部格式。在未实测版本上写入前先执行 `--list`，并保留 `_edem_backup/` 备份。
- 工具只读写你本地已有的仿真文件，求解仍需合法的 Altair EDEM 授权。

## 目录结构、测试与许可

```text
SKILL.md                         给 agent 使用的通用技能说明（无宿主绑定）
scripts/edem_set_param.py        单 deck 体检、改参、无头几何替换与 CSV 模板导出
scripts/edem_geometry.py         STL/STEP 读取、拓扑法线校验、HDF5 替换与帧守卫
scripts/edem_batch.py            CSV/XLSX 矩阵批量派生 deck 与求解队列
scripts/edem_batch_from_xlsx.py  旧版兼容入口（委托给 edem_batch.py）
examples/                        示例矩阵与无 EDEM 试跑 Demo
benchmarks/                      可复现纯 Python 基准套件与实测报告
tests/test_edem_deck_editor.py   合成 HDF5 与 .dfg 核心回归测试
tests/test_cli_boundaries.py     edem_batch_from_xlsx.py 直测与 CLI 边界测试
tests/test_geometry_replace.py   STL/STEP 读取、法线自纠、ID/TS0 同步、--geometry ALL 与帧守卫测试
tests/test_bench_cli.py          基准脚本 CLI 与无 EDEM Demo 冒烟测试
```

运行测试无需安装 EDEM：

```bash
python -m pytest tests -v
```

开源协议为 MIT，见 [LICENSE](LICENSE)。
