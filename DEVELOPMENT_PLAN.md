# Northwind Customer Intent Triage Agent — Development方案

## 设计目标

为 Northwind Home Services 构建一个客户意图分类 agent，对每条入站消息产出结构化的 triage 决策（category / priority / route_to / draft_reply / needs_human_review / reasoning）。

## 核心设计决策

### 1. Single Agent, Segmented Prompt

采用**单 agent 架构**，在 prompt 内部通过清晰的 section 分离"规则执行"和"主观判断"两类职责。

理由：
- 评分标准明确要求 "A clear separation between rule-following (SOP) and judgement (escalation, tone)"
- 同时也明确反对 "Architectural complexity for its own sake — five agents and a router for a problem that fits in one prompt"
- 单 agent + 分段 prompt 是两者的最佳平衡点

Prompt 分段结构：

| Section | 职责 | 性质 |
|---------|------|------|
| ROLE & OUTPUT FORMAT | 定义角色身份，规定 JSON 输出 schema | 固定 |
| SOP RULES | category / priority / route_to 的映射规则，直接来自 02_Northwind_SOP.pdf | 规则执行（确定性） |
| SERVICE CATALOGUE | 服务范围、定价约束、"from" 价格处理规则，来自 03_Service_Catalogue.pdf | 规则执行（确定性） |
| JUDGEMENT & ESCALATION | needs_human_review 的判断标准：模糊场景、SOP 与 catalogue 冲突、超出政策范围 | 主观判断 |
| TONE & DRAFT REPLY | 语气指南（来自 04_Tone_and_Style_Guide.pdf）、draft_reply 写法规范 | 主观判断 |

### 2. 框架选择：Python + LiteLLM

| 考量 | 选择 |
|------|------|
| 轻量级 | 不引入 LangChain / CrewAI 等编排框架，核心逻辑就是一次 LLM 调用 |
| 不绑定模型 | LiteLLM 统一 OpenAI / Anthropic / Google 等 provider 的 API，换模型只改一个字符串 |
| 结构化输出 | 使用 response_format 或 instructor 库强制 JSON schema 输出 |

### 3. 结构化输出 Schema

```json
{
  "category": "BOOKING | QUOTE | COMPLAINT | EMERGENCY | BILLING | OUT_OF_SCOPE",
  "priority": "P1 | P2 | P3",
  "route_to": "string",
  "draft_reply": "string",
  "needs_human_review": true | false,
  "reasoning": "string (1-3 sentences)"
}
```

## 项目文件结构

```
agent/
├── main.py              # 入口：读取消息、调用 agent、输出结果
├── prompts.py           # 分段 prompt 定义（SOP / judgement / tone）
├── evaluate.py          # 对比 benchmark 计算准确率
├── requirements.txt     # 依赖：litellm, instructor, pydantic
├── output/
│   └── results.json     # agent 运行结果
│
├── 01_Candidate_Brief.pdf
├── 02_Northwind_SOP.pdf
├── 03_Service_Catalogue.pdf
├── 04_Tone_and_Style_Guide.pdf
├── 05_Inbound_Messages.json
├── 06_Benchmark.json
└── 07_Evaluation_Rubric.pdf
```

## 开发步骤

### Step 1: 环境搭建
- 初始化项目，安装依赖（litellm, instructor, pydantic）
- 用 Pydantic model 定义输出 schema，确保类型和枚举值约束

### Step 2: Prompt 编写
- 精读 SOP / Service Catalogue / Tone Guide 三份文档
- 按 5 个 section 编写 prompt，将文档中的关键规则提炼嵌入
- 重点处理：SOP 与 catalogue 冲突的场景、"from" 价格不可直接报价、模糊/交叉意图的 escalation 规则

### Step 3: Agent 主流程
- 读取 05_Inbound_Messages.json
- 对每条消息调用 LLM（带分段 prompt + 消息内容）
- 解析结构化输出，保存到 results.json

### Step 4: 评分 & 自评
- 实现 evaluate.py：计算 strict accuracy 和 per-field accuracy
- 逐条对比 benchmark，识别分歧和失败案例
- 撰写 3-5 个与 benchmark 不一致的案例分析

### Step 5: Write-up
- 整理 agent 设计说明、最终 prompt、准确率、案例分析、next steps

## 关键注意事项

1. **不要为 benchmark 手动调参** — 先写 prompt，再跑评分，发现分歧在 write-up 中分析
2. **价格处理** — catalogue 标注 "from" 的价格不可在 draft_reply 中直接报价
3. **语气** — 避免 generic LLM voice（过度道歉、空泛表述），draft_reply 要贴合 Tone Guide 的风格
4. **模糊场景** — 遇到 SOP/catalogue 冲突或未覆盖的情况，设 needs_human_review=true 并在 reasoning 中说明
