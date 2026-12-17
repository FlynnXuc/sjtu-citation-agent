# 王瑞代表作引用调查

调查截止日为 2026 年 12 月 11 日。入口为 `agent.py`，输入样例为 `input.json`。仓库包含可离线回放的原始运行结果，课程报告与幻灯片另附。

## 现场演示

在当前目录运行下列命令。它们读取本次真实运行记录，脱网可用，只需要 Python 标准库。

```bash
python3 demo.py E09
python3 demo.py E16
python3 demo.py E21
```

E09 展示训练数据复用、原文补查和 ACL Fellow 身份核验，E16 展示公开版本切换，E21 展示翻译基线及复核结果。也可直接在浏览器打开 `run_original/report.html`，搜索证据编号。外部论文及官方名录链接需要联网。

## 联网复现

使用 Python 3.10 或更高版本。下面的安装与运行命令适用于 macOS 和 Linux。Windows 可从 `.venv\Scripts` 激活环境。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python agent.py --input input.json --cache snapshot --out rerun
```

OpenAlex 公共端点可直接尝试。若收到限流或需要配额，可在当前 shell 设置 `OPENALEX_API_KEY`，再用新的缓存目录或重新执行。API Key 从环境读取，快照名称和日志中的 URL 省略该参数。网络连接、文献版本与索引排序变化会影响新运行的结果。新运行产物写入 `rerun`，原始记录留在 `run_original`。

完成联网运行生成自己的缓存后，可以运行：

```bash
python agent.py --input input.json --cache snapshot --offline --out rerun_offline
```

`--offline` 只读取已有缓存，历史输出的离线演示用 `demo.py`。提交包保存原始产物和网络来源记录，论文全文按证据链接查阅。

## 系统配置

- 策略模型为可解释的规则，无运行时 LLM 调用、模型权重或训练过程。
- 首先读取学院页面中的代表作区块，再按配置主题匹配代表作并对齐 DOI。若图谱作者 ID 分裂，保留两个 ID，通过原论文首页联系实际身份。
- 用 OpenAlex cites 端点取得后续引文，调研方向可在 `scope.focus` 修改。时间过滤、样本上限、PDF 版本限制和请求预算见 `input.json`。
- 补查优先读开放 PDF。若已下载 PDF 无足够文本层、响应不可解析或下载失败，则按元数据优先级换版本。正文锚点扫描通过别名匹配，书目核对用参考文献题名或 arXiv 号。作者身份自动提示来自 ACL 官方名单。
- `复核说明.md` 包含用相同步骤检查分类的复现提示词。提示词用于原文复核，CLI 运行由 Python 规则负责。

## 结果文件

| 文件 | 内容 |
| --- | --- |
| `run_original/input.json` | 实际运行输入及调研范围 |
| `run_original/selection.json` | 学院源发表列表和入选作品 |
| `run_original/report.html` | 系统原始中文调研报告 |
| `run_original/evidence.csv` 和 `evidence.json` | 每篇入样文献的下载版本、页码、短引、核查状态、自动标签和身份线索 |
| `run_original/coverage.json` | 每篇代表作的候选数、样本数、全文数、正文匹配与自动标签统计 |
| `run_original/trace.jsonl` | 原始过程记录，含请求 URL、校验值、身份消歧、补查、换版本及停止 |
| `review.json` | 另行标注的原文复核记录，按证据编号对照系统输出 |

PDF 页号从文件首页计数，与论文印刷页码可能不同。CSV 中的列表字段采用 JSON。自动标签只反映规则读到的文本信号，报告结论使用附录所列复核证据。
