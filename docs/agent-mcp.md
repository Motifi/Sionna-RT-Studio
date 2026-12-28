# 本地 STDIO 上手指南 · 建模、静态 CSI、轨迹与 A3

从 [十米参考场景](../examples/agent/ten-metres.json) 开始。客户端只需能启动本地进程并读写标准输入输出。MCP 和 Python API 共用同一组工具，真实求解经过 Studio 的场景编译、Sionna RT、任务队列和归档发布。无需启动 Vite、FastAPI 服务或桌面版。

同一个 `scripts/studio_mcp.py` 提供 17 个工具。轨迹计划随预检和启动参数传递，项目修订保存场景，v5 导出不包含轨迹计划和历史。要复查特定轨迹，请同时保留原计划、修订、校验标识、请求键和运行 ID。浏览器同窗对比另见 [A3 计时与离线复核](a3-timing.md)。

| 本轮验证层级 | 实测范围 |
|---|---|
| 本地配置 | 打印并核对 `--client-config` 和 `--schema`。使用已有虚拟环境和绝对路径，未修改客户端配置 |
| 发现 | 自建 STDIO 子进程跑通文末五个协议日期，工具列表与离线 schema 相同。只发现不会建库 |
| 调用 | 本地子进程实调建项和预检错误路径。合成环境测试预检、排队、取消与重试。首次业务调用即使有只读提示也可能建库或恢复 pending |
| 真实求解 | 本次移植未运行 Metal，状态为 blocked。下文求解示例需可用的 RT 环境。 |

未用 ChatGPT 网页、Codex、Claude Code 或 DeepSeek 客户端验收本版，未验证自然语言自主建模、远程接入或云端兼容性。

## 先跑通一次

在**本版本的源码目录**运行下列命令。`PY` 指向已能运行 Studio 的虚拟环境解释器，保留虚拟环境的可执行路径。`ROOT` 指向含 `scripts` 和 `backend` 的目录。初次加载 Sionna 或生成缓存可能需要几十秒。

```sh
PY=/absolute/path/to/.venv/bin/python
ROOT="$PWD"
"$PY" -I -B "$ROOT/scripts/studio_agent_example.py" --brief
```

[参考客户端](../scripts/studio_agent_example.py) 通过子进程的标准输入输出完成全部调用。默认新建并保留临时目录，路径会打印到 stderr。`--brief` 显示简明结果。去掉这个选项，stdout 会输出一份可保存的 JSON 报告，包含 ID、预检、阶段、指标、前两条路径、前两个频点和导出收据。`--workspace /绝对路径/新目录` 可指定空目录，示例拒绝复用非空目录。`--modern` 从 2026 版发现流程开始，默认从 2025 版开始。

| 修订 | 操作 | 应核对的证据 |
|---|---|---|
| 1 | AP 和 UE 同高 1.5 m，向东相距 10 m，3.5 GHz、20 dBm、单端口各向同性、仅直达 | 1 条 LOS，约 −43.329 dBm、33.356 ns，和自由空间理论值相差小于 0.01 dB 和 0.001 ns |
| 2 | 把混凝土实体的中心从北向 12 m 移至 0 m，挡住直达线 | `NO_PATH`、0 条路径，功率和时延为 null，信道系数为零 |
| 3 | 替换为三层办公室，1 AP、2 UE、收发各 2 端口，反射深度 1 | 真实模板网格和链路结果，CFR 形状 `[1,2,2,1,2,64]` |

客户端在每次启动后用同一请求键重发，检查返回同一任务。最后关闭进程，换另一版协议重新连接，确认第一版完整结果仍可读取。各设备的浮点末位、采样路径或轮询能观察到的阶段可能不同。

## 工作区与异常退出

在宿主命令行选自己控制的空目录或已有的 Studio agent 目录。工具不能指定目录、磁盘文件名或归档运行 ID。使用绝对路径，禁止 `..`。仅在 macOS 上识别由 root 拥有且指向预期位置的系统别名 `/tmp` 和 `/var`，分别展开为 `/private/tmp` 和 `/private/var`。其他符号链接包括任意上级链接都拒绝。请直接填物理路径。`--client-config` 只显示展开后的启动参数，目录可能还未创建。可随时在本机只读查看已存在的工作区。

```sh
"$PY" -I -B "$ROOT/scripts/studio_mcp.py" --workspace "$LAB" --inspect-workspace
```

- `actualRoot` 给出展开后的绝对路径，`rootIdentity` 给出本次打开的设备号和 inode。目录切换或被替换后，请先人工核对。机器路径只供本机核查。打开宿主时沿路径逐段禁止跟随链接，用已打开的目录和文件执行读写，复核身份。每个活动宿主独占根目录及标记文件的系统锁。进程退出后内核释放锁，**保留标记文件**。
- `metadata=readable` 表示可以读取收据，进程退出码为 0。`unconfirmed` 表示元数据忙、损坏或状态不确定，退出码 1。无有效工作区或参数错误返回 2。只读检查不会初始化、恢复或提交事务。`unconfirmedReceipts` 中的 `pending` 可能仍在运行，`interrupted` 表示没有确认结果。`projects` 中 `unmatchedEntries` 是没有匹配成功收据的非暂存条目，`missingRunDirectories` 是找不到对应正式目录的成功记录。这里不做全量哈希校验，活动写入时各项可能来自不同瞬间。
- `unpublished` 只列 `.stage-*` 名称及类型。`studio_get_project` 只返回这类目录数和不确定条目数。暂存内容可能完整、未写完或正在写入。程序不进入残留暂存目录推断归属，不自动转正、删除或移动。异常或取消后可能累积占用磁盘。保留现场，记录根目录身份、请求键及任务 ID。
- 正式发布依赖同一父目录内核原子排他重命名。目标已有任何条目都保留。不要根据目录名自行挂接收据。重连时仅对 `pending` 检查有且仅有一个归属、请求和文件清单匹配的正式结果。读取结果时核对收据、摘要、清单、原始输入与求解时记录的运行环境，重算当时的预检标识。路径、CFR 在使用时校验对应内容。重连恢复待确认任务和离线查看前还要复核归档文件清单、有效校验和、原修订和文件树。普通摘要读取不会扫描所有文件，哈希也不提供发布者签名。没有充分证据恢复待确认任务时返回 `interrupted / STATUS_UNCONFIRMED`。相同键和参数返回原收据。确需重算时，先确认原状态并明确使用新键。
- Python 需支持 SQLite `serialize/deserialize`。单宿主用内存事务，通过锁定的文件描述符保存整个元数据镜像，成本随元数据量增长。写入前将旧镜像同步至 `.studio-metadata-previous`，写后核对完成才清空本次缓冲区。发现已有非空缓冲、遗留 SQLite 日志或不能确认的数据库则停止写入，**原样保留**。不要删除、改名或手工回填缓冲区和锁标记。可换独立空目录处理后续实验。
- 适用本机受信任的 POSIX 存储。macOS 用 `renameatx_np`，Linux 用 `renameat2`，缺原语或文件系统不支持时禁止覆盖式回退。本轮实测 macOS。Windows 缺这些目录操作，未提供支持。切勿让其他工具同时写入该目录，尤其不要同时用旧版本宿主或外部 SQLite 客户端打开。防误操作和进程中断的检查无法保证抵抗同一用户任意篡改、掉电、磁盘损坏或网络文件系统异常。

## 连接客户端

先为**每个并行客户端**选择独立目录。下面只向终端打印参数或工具 JSON，不写客户端配置，不占用目录。服务器命令需要绝对路径，参数要逐项传递。`-I` 隔离 Python 的用户搜索路径，`-B` 避免写入字节码，`-u` 方便 stdio 即时通信。

```sh
LAB="$(cd "$ROOT/.." && pwd)/agent-lab"
"$PY" -I -B "$ROOT/scripts/studio_mcp.py" --workspace "$LAB" --client-config
"$PY" -I -B "$ROOT/scripts/studio_mcp.py" --schema
```

把生成的 `mcpServers.studio.command` 和逐项 `args` 填入支持启动本地 STDIO 进程的宿主。一次只让一个宿主打开同一工作区。发现后调用 `studio_capabilities`，核对 `engine.ready` 和 `engine.variant`。列表可见并不能证明环境可以求解。

### 七点轨迹示例

从源码根目录运行。先按上文设置 `PY`，用新建的绝对路径作 `LAB`。脚本复用本地 [参考客户端](../scripts/studio_agent_example.py) 和 [精确输入](../examples/agent/trajectory.json)。若中断，保留打印出的 LAB，在原目录用相同参数重跑 Python 段。请勿反复新建工作区或更换请求键。

```sh
LAB="$(mktemp -d /private/tmp/srts-demo.XXXXXXXX)"
echo "$LAB"
"$PY" -I -B - "$LAB" <<'PYTHON'
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "scripts"))
from studio_agent_example import connect

data = json.loads(Path("examples/agent/trajectory.json").read_bytes())
with connect(Path(sys.argv[1]), modern=True) as (call, tools):
    print(len(tools), call("capabilities")["engine"])
    project = call("create_project", requestKey="demo-create", model=data["model"])
    pid = project["projectId"]
    params = dict(projectId=pid, revision=project["revision"], plan=data["plan"])
    checked = call("validate_trajectory", **params)
    args = dict(**params, validationId=checked["validationId"], requestKey="demo-trace")
    job = call("start_trajectory", **args)
    print(args, job, flush=True)
    while job["status"] in ("queued", "running", "cancelling"):
        time.sleep(.2)
        job = call("job_status", projectId=pid, jobId=job["jobId"])
    if job["status"] != "succeeded":
        raise SystemExit(str(job))
    run = dict(projectId=pid, runId=job["runId"])
    print(run, call("get_trajectory", **run)["handoverCount"])
    offset = 0
    while offset is not None:
        page = call("replay_a3", **run, timeToTriggerMs=80, offset=offset, limit=2)
        for row in page["samples"]:
            print(row["index"], row["timeS"], row["servingApId"], row["event"])
        offset = page["nextOffset"]
PYTHON
```

轨迹限 2–4 个 AP、恰好一个指定 UE、可选实体、无建筑模板。每个采样点显式给出 `x,y,z,timeS`。z 为绝对天线中心米数，不叠加 UE 基准高度。2–100 点，从 0 秒开始，最长 3600 秒，按解析后浮点数的最短十进制表示比较，间隔至少 1 微秒。过多小数位若已舍入到相同浮点值就无法区分。逐点校验，不插值或证明点间可通行。

示例以 3 dB 迟滞、250 ms TTT 求解。索引 3 首次合格，计时从零开始，索引 5 切向 E。改为 80 ms 在索引 4 切换。每个候选独立计时，等于门限即失格，到期者中选最强，同强按 AP 存档顺序。全断释放，重连不计切换。无径返回 null。分页先计算完整时间轴，事件只在对应页出现。试算不追踪、不覆盖原结果。这里采用离散 A3 v3，未实现完整 NR 测量与信令。

### 断连、归档与重放

- 收不到启动回复时让原宿主排空，原工作区重连后原样重发，包括 `requestKey`。相同键不同内容会冲突。已提交任务取回原 jobId。状态未确认时保留现场，先用 `--inspect-workspace` 只读清点，再核对任务。不要用新键自动重算。
- 只使用可信本地用户独占的物理目录。先把暂存改为随机隐藏名，再核对目录身份并排他发布。两次改名之间退出会留下暂存。能写同一目录的进程仍可能在最后改名时调换隐藏源名，使正式名被占用。此时核验失败不能视作成功，不自动搬回、删除或覆盖。
- 恢复与轨迹读取检查原修订、预检绑定、重建的求解输入、已知代码集合、文件树、NPZ 和逐链路预览。仅识别本版及 round7、round8 的已知重放代码集合，升级可能导致旧档拒读。大档每页都要核验，耗时和内存会增长。静态摘要仅校验相关成员。
- 文件自带的哈希无法认证有权改写归档和重算清单的人。仅对可信来源的 ZIP 在全新私有目录解压，用可信源码运行 `"$PY" -I -B "$ROOT/backend/csi_replay.py" /绝对路径/解压目录`。脚本从校验过的快照重算并排他创建 `csi-replay.npz`。不要执行未知归档的脚本或安装其中依赖。A3 试算不需要执行该脚本。
- 请求与本版新增的回复预算均为 512 KiB，包含 LF。客户端需要能读完整行，64 KiB 的读取器可能不足。旧版大回复属于兼容风险。ID 的 ASCII 转义 JSON 编码不超过 4096 字节（含引号），超出在执行前返回 `-32600` 和空 ID。字段路径最多回显 160 字符。最终编码超预算时保留合法 ID，返回完整 `-32603` 错误。缩小分页或按原键查状态。

### 给 agent 的首次任务

> 先调用 studio_capabilities 核对真实引擎。用新请求键新建名为“直达基准”的独立项目。坐标系 ENU_m，ap1 在 (0,0,1.5) m、20 dBm，ue1 在 (10,0,1.5) m。添加混凝土实体 lab，中心 (5,12) m，长宽高 (4,4,6) m。3.5 GHz、maxDepth 0，64 个子载波，30 kHz。读回模型和默认值，核对位置与预检，提交一次 CSI，按 jobId 轮询，成功再读结果、首条路径和前两个频点，导出同一修订。给出 projectId、revision、jobId、runId、实际后端、链路功率、首径和导出相对路径。失败时保留错误码，不编造结果或自动重算。

客户端可能为工具加服务名前缀。通过工具列表找到对应项。联机模型通常会看到提交的参数和工具返回值。本地 stdio 只约束服务器通信方式，不能保证所选客户端的模型在本地执行。

## 工具契约 1.0

通过 `tools/list` 或 `--schema` 获取与实际校验共享的输入 JSON Schema。对象拒绝未知键，不把字符串、布尔值隐式当作数值。工具参数和响应均为 JSON 对象。工具成功时取 `result.structuredContent`，`result.content[0].text` 也含同一对象的 JSON。工具失败时 `result.isError=true`，读取 `error.code`、`message` 和 `issues`。下表的方括号表示可选参数。

| 工具 | arguments | 结果与注意事项 |
|---|---|---|
| `studio_capabilities` | `{}` | `engine.ready`、真实后端及版本、坐标、单位、限制和工作流。不可用时仍可管理模型 |
| `studio_list_projects` | `[offset, limit]` | 本目录内最近修改的项目。默认 20，最多 50。`nextOffset=null` 表示结束 |
| `studio_create_project` | `requestKey, model` | 原子创建，返回 `projectId, revision=1, name`。相同键和相同规范化模型返回原创建收据 |
| `studio_get_project` | `projectId, [revision]` | 省略版本取最新，返回完整默认值、`latestRevision`、保存时间和该版最近 10 个 `recentJobs` |
| `studio_update_project` | `projectId, expectedRevision, model` | 在当前版上追加一个完整版本。先读回再修改，省略可选字段会回到默认值。不会删除旧版 |
| `studio_validate` | `projectId, revision` | 只校验最新版，给出 `validationId, sceneId, geometryId`、物理材料、位置、链路数、求解选项和字节预算 |
| `studio_start_csi` | `projectId, revision, validationId, requestKey` | 复核输入版本、场景和运行环境后入队，返回任务收据。该键在项目内幂等 |
| `studio_validate_trajectory` | `projectId, revision, plan` | 核对采样、几何、计划、运行环境和通道预算，返回两段式 `validationId` |
| `studio_start_trajectory` | 上一行参数及 `validationId, requestKey` | 与静态任务共用项目内的键、队列和恢复逻辑 |
| `studio_get_trajectory` | `projectId, runId, [offset, limit]` | 逐点原记录、候选计时与事件。偏移从 0 开始，每页默认 10、上限 20 |
| `studio_replay_a3` | 上一行参数及 `timeToTriggerMs` | 在完整轨迹试算 0–5120 ms，保留 `recordedConfig`，按 `nextOffset` 翻页 |
| `studio_job_status` | `projectId, jobId` | `status, stage, queuePosition, canCancel, runId, errorCode`。仅 `succeeded` 时有可用 `runId` |
| `studio_cancel_job` | `projectId, jobId` | 排队中可取消。运行中会在下一安全检查点处理，发布开始后不能取消。继续查终态 |
| `studio_get_result` | `projectId, runId` | 原修订、任务、校验标识、场景、求解环境、载频、CFR 轴与形状、各 AP–UE 链路指标 |
| `studio_get_link` | `projectId, runId, apId, ueId, [offset, limit]` | 链路指标与降功率排列的传播路径，默认 5，最多 20。取下一页用返回的 `nextOffset` |
| `studio_get_cfr` | 上一行的参数及 `[txPort, rxPort]` | 默认第 0 端口，频点默认 16，最多 64。返回链路状态、路径数、频偏和复系数 |
| `studio_export_project` | `projectId, revision` | 写入 `exports/<projectId>-r<revision>.json`。返回相对路径、SHA-256、字节数、归档根目录和本修订最近 10 个成功 `runId`。相同内容可重复导出，冲突时保留原件 |

### 模型字段与物理边界

`model` 的最小示例可直接使用 [ten-metres.json](../examples/agent/ten-metres.json)。以下约束也适用于更新，完整范围以工具 Schema 和跨字段校验为准。

- `name` 去除首尾空白后 1–80 字符。`coordinateFrame` 固定为 `ENU_m`，x 东、y 北、z 上，单位米。坐标原点为合成参考点，投影锚点经纬度均为 0，不代表真实地理选址。
- `blocks` 可为空，最多 16 个从地面向上的封闭实体。`eastM,northM` 为中心，各在 −250 至 250 m，`lengthM` 沿东、`widthM` 沿北，均为 0.25–150 m，底面积至少 0.5 m²。`heightM` 为 1–120 m。`material` 支持 `itu_concrete, itu_brick, itu_glass, itu_metal, itu_wood, itu_plasterboard`。若所选材料在当前频率需由引擎换成其他材料，预检拒绝求解。
- `template` 可选一个 Studio 分层建筑。按平台原字段填 `id, name, east, north, length, width, height, floors, layout`。中心和尺寸均为米，长宽各 8–150，层数 1–6，总高 3–36，每层 2.7–6。`layout` 选 `office` 或 `apartments`。`baseZ=0`，`rotationDeg` 从东向逆时针旋转，范围 [0,360)。可进入模板内部，设备中心须避开物理三角面至少 1 mm。预检不承诺发现所有几何重叠。
- `aps` 和 `ues` 各 1–4 个。每个对象有 `id, eastM, northM, upM`，水平范围同实体中心。`upM` 是距 z=0 的绝对天线中心高度 0.05–200 m，导入 UI 后仍为 ENU 高度。两中心至少相距 1 cm，不能位于封闭实体内或贴面。AP 另需 `powerDbm` 总发射功率 −60 至 60 dBm。`azimuthDeg` 从北顺时针 [0,360)，90° 向东。`elevationDeg` 仰角 −90° 至 90°。两角默认为 0°。
- ID 以英文字母开头，其后可用英文字母、数字、连字符或下划线，总长 1–40，全场唯一。模板 ID 和其 `--` 部件前缀保留。`requestKey` 为 1–64 个同类字符，首字符也可为数字。项目和任务 ID 为小写 UUID v4，运行 ID 为 32 位小写十六进制。每个标识都应原样传回。
- 浏览器 v5 导入和导出保留非全零的历史项目 ID，要求 8-4-4-4-12 小写十六进制格式，不限制版本位。新 ID 为 v4。v5 全零或不合格式时拒绝导入，不重新分配历史。早于 v5 的导入沿用迁移逻辑分配新 ID。MCP 的项目和任务 ID 还要满足 v4 及其变体位，浏览器可读的历史 ID 不一定是工作区中的有效标识。

| `radio` 字段 | 单位、范围和默认值 |
|---|---|
| `carrierFrequencyGhz` | 必填，1–100 GHz |
| `maxDepth, refraction` | 0–3，默认 0，仅 LOS。正深度启用镜面反射。折射默认关，若开需正深度。无漫反射或绕射 |
| `txArray, rxArray` | [水平数, 垂直数]，每边 1–4，默认 [1,1]。同侧设备共享，V 极化 |
| `txPattern, rxPattern` | 默认 `iso`，也可用 `dipole, hw_dipole, tr38901` |
| `numSubcarriers, subcarrierSpacingKhz` | 1–256，默认 64。间隔 1–1000 kHz，默认 30 kHz，送入求解器为 30000 Hz |
| `normalizeDelays` | 默认 false。true 时每条链路的 CIR/CFR 以首径为零，路径详情和首径指标仍为绝对传播时间 |
| `pathSamplesPerSource, pathSeed` | 每源 10000–200000 条采样射线，默认 10000。种子整数 0–2147483647，默认 42 |
| `systemBandwidthMhz, noiseFigureDb` | 系统带宽 1–1000 MHz，默认 100。噪声系数 0–40 dB，默认 7。用于项目与链路设置，CFR 频点按子载波配置生成 |

预检返回的 `cfrBytes` 是未压缩 complex64 数据量。`cirBytesPerPathSlot` 是每个补齐路径槽的 CIR 系数、时延与有效标志合计字节数。实际槽数取决于追踪，二者都不代表峰值显存或磁盘占用。沿用 Studio 的 CIR+CFR 256 MiB 未压缩上限。

### 结果和异常的读法

- 静态链路工具固定在一次采样 `sampleIndex=0`。按原运行的 `apIds, ueIds` 配对，各链路独立。`LOS` 表示至少有一条直达径，`NLOS` 表示只有非直达径。`NO_PATH` 指该模型、求解选项和采样预算下没有解析到路径，不能由零系数反推，更不能解释为实测功率 −200 dBm。
- `totalRxPowerDbm` 采用 Studio 的链路统计，发射侧做单位范数均匀预编码，接收侧逐端口功率求和，再将各路径的线性功率相加换回 dBm。`firstArrivalDelayNs` 是最早到达时间，`rmsDelaySpreadNs` 按路径功率加权。`strongestPathPowerDbm` 属于最强单径。无径时这些量为 null。
- `materialStatus` 为 `resolved` 时，`materials` 按交互顺序给出本次求解由物体 ID 查实的场景无线材质。直达径为 `not_applicable`。老数据、缺少来源或任意一跳无法可靠对应时为 `unknown`。后两者均返回空数组，不能据此判定没有发生反射。
- `powerRank` 从 1 开始，`pathId` 只在本次运行的该链路内解释。`distanceM, delayNs, receivedPowerDbm, pointsEnuM` 分别是路径长度、绝对时延、该径功率和各顶点坐标。`get_link` 给出传播路径摘要。原始逐端口 CIR 存放于 `runs/<projectId>/<runId>/csi.npz` 的 `a, tau_geometric, valid_paths`，当前未开放逐端口 CIR 工具。
- CFR 的 `h_freq` 轴按 `[time, ue, rxPort, ap, txPort, subcarrier]` 排列。分页偏移和端口从 0 开始。`hFreqRealImag[i]=[实部, 虚部]` 是单对端口在 `frequencyOffsetsHz[i]` 对应频偏处的原始复信道增益，频偏相对载频。它没有乘上 AP 发射功率或应用预编码。UI 的平均 |H|² 曲线及链路功率有各自的统计口径。
- `queued → running → succeeded` 是正常流程。阶段包括 `waiting, preparing, tracing, processing, saving, finished`，很快的作业可跳过部分轮询观察。每个宿主最多排队 4 项。取消可能先进入 `cancelling`。终态还包括 `cancelled, failed, interrupted`，此时无结果可取。建议间隔 0.2–1 秒轮询并设置客户端超时。
- 创建项目的 `requestKey` 在目录内唯一，启动任务的键在项目内唯一。丢失响应先用完全相同的参数和键重试。编辑响应丢失时读取最新修订核对，不盲目递增版本。新建编辑和启动都不能覆盖已发布的运行。断开 stdin 会先排空已接受的队列。进程若被强制终止，下次打开时只确认归属、校验标识、已发布摘要和关键文件校验和都吻合的唯一运行，否则记录 `interrupted`，不会自动重提。
- 工作区含标记、SQLite 元数据、`runs/` 和 `exports/`。同一目录仅允许一个活动写入宿主。不要移动归档、编辑元数据、替换链接或把工程原件作为工作区。只选自己控制的新目录。工作区依据本机文件系统权限隔离，未实现多租户鉴权、加密存储或自动清理。归档沿用 Studio 离线重放格式，含重放所需的本地代码，不能将整个归档交给外部 agent。

| 故障 | 安全处理 |
|---|---|
| `INVALID_ARGUMENT, INVALID_SCENE` | 根据 `issues[].field` 和 `reason` 改输入。校验报告的 `/model/aps/0` 等路径指向可编辑模型。提交失败不会进入求解队列 |
| `STALE_REVISION, VALIDATION_MISMATCH` | 读最新模型，核对本意，必要时更新，重新获取同版本的 `validationId` |
| `REQUEST_CONFLICT` | 先找出已使用该键的项目或任务。确定有新意图后再换键 |
| `NOT_FOUND, LINK_NOT_FOUND, OUT_OF_RANGE` | 按所在项目核对原 `runId`、AP/UE、端口或分页位置。不能跨项目关联 |
| `WORKSPACE_BUSY, WORKSPACE_INVALID, STORAGE_ERROR, EXPORT_CONFLICT` | 关闭同目录另一宿主，或选择新目录。检查路径和磁盘，不清空原目录或覆写冲突文件 |
| `CSI_ARCHIVE_CONFLICT, CSI_ARCHIVE_UNSUPPORTED` | 保留所有条目。先检查目标占用或存储能力，在支持排他发布的独立工作区开展新实验 |
| `METADATA_UNCONFIRMED, STORAGE_UNSUPPORTED` | 停止写入，先按上述命令只读检查。保留缓冲区、数据库及日志，核对 Python 环境 |
| `ENGINE_UNAVAILABLE` | 检查现有 Python 环境和 Mitsuba 后端。工具不会生成模拟结果 |
| `QUEUE_FULL, SOLVE_FAILED, CSI_ARCHIVE_IO, CSI_ARCHIVE_IDENTITY, CSI_ARCHIVE_LOCATION` | 查看任务的 `errorCode, recovery` 和 stderr，处理原因后按需以新键提交 |
| `STATUS_UNCONFIRMED, ARCHIVE_INVALID` | 停止复用不确定结果，保留原件，检查历史、归档校验和与项目归属 |

### 离线查看同一运行

先在 agent 端调用 `studio_export_project`，传入结果中原来的 `projectId, revision`。JSON 仅含输入，历史位于相同工作区的 `runs/`。一个项目的多个修订共享项目 ID，请用具体的 `runId` 核验。导入已有用户浏览器可能改变该浏览器的自动保存。建议用下面的独立查看方式。

已有生产构建、Playwright 和 Chrome 时可使用 [归档查看脚本](../scripts/studio_agent_review.py)。把 `SITE` 指向含 `index.html` 的构建目录，`LAB`、`PID`、`RID` 分别替换为工作区、项目 ID、运行 ID。脚本以只读模式查收据，核对已有 v5 导出和归档。缺失导出时返回 `EXPORT_REQUIRED`。使用临时浏览器与进程内 FastAPI，拦截页面请求，不监听端口。此窗口仅供复核，新计算和写入后端的请求会被阻止，关闭后浏览器临时修改不保留。

```sh
"$PY" -I -B "$ROOT/scripts/studio_agent_review.py" "$SITE" "$LAB" "$PID" "$RID" --channel chrome --show
```

将 `--show` 换为 `--screenshot /绝对路径/全新文件名.png` 可在无头模式创建一张截图。脚本拒绝覆盖已有图片。MCP 本身既不控制 GUI 也不需要 Playwright。

## 开发者接口与回归

直接 Python 调用使用同名参数和响应，在源码根目录运行。每个 `Studio` 对象由同一宿主线程管理，工作线程执行真实求解。使用 `with` 正常结束。`AgentError` 提供 `code` 和 `issues`。新工作区仅在第一次工具调用时由 stdio 打开，握手和工具发现不需要占用工作区。

```python
from pathlib import Path
from tempfile import mkdtemp
import json
from backend.studio_agent.service import Studio

model = json.loads(Path("examples/agent/ten-metres.json").read_text(encoding="utf-8"))
with Studio(Path(mkdtemp(prefix="studio-python-"))) as host:
    created = host.call("studio_create_project", {"requestKey": "sample", "model": model})
    scope = {k: created[k] for k in ("projectId", "revision")}
    print(host.call("studio_validate", scope))
```

MCP 只实现当前工作流所需的工具子集。每帧单行 UTF-8 JSON-RPC 2.0，以 LF 分隔，输入最多 512 KiB，日志走 stderr。支持 [2025-11-25 初始化流程](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) 和 [2026-07-28 发现流程](https://modelcontextprotocol.io/specification/2026-07-28/server/discover)。前者先 `initialize` 再 `notifications/initialized`，后者在每次请求带协议元数据，具体见 [示例的 connect](../scripts/studio_agent_example.py)。旧版 `initialize` 的 `capabilities` 和新版每次请求的 `clientCapabilities` 均须为对象。两者的 `clientInfo` 都需要非空字符串 `name` 和 `version`。空对象、缺失或只含空白的名称或版本均报 `-32602`。兼容的旧版日期还有 `2025-06-18`、`2025-03-26` 和 `2024-11-05`。未知旧版日期协商到 `2025-11-25`，未知的新版逐请求版本返回 `-32022`。协议错误在顶层 `error`，与工具域错误和异步失败分开。只提供工具，不实现资源、采样或远程 HTTP。取消求解请调用 `studio_cancel_job`。

[输入模型](../backend/studio_agent/contract.py) → [场景编译与 v5 映射](../backend/studio_agent/model.py) → [任务持久化](../backend/studio_agent/jobs.py) → [与 FastAPI 共用的 CSI 服务](../backend/csi_service.py) → [归档读取](../backend/studio_agent/results.py)。前端和求解器没有第二套计算逻辑。

```sh
"$PY" -B -m unittest backend.tests.test_studio_agent backend.tests.test_studio_mcp
SRTS_TEST_RT=1 "$PY" -B -m unittest backend.tests.test_studio_agent_rt backend.tests.test_studio_hosts_rt backend.tests.test_studio_mcp
```
