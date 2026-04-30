# How to Run

## 1. Create a Python environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Set the model API key

This project calls the model through LiteLLM. The default model is `openai/gpt-5.4-mini`, so set an OpenAI API key before running:

```bash
export OPENAI_API_KEY="your_api_key_here"
```

You can also use another LiteLLM-supported model by setting `TRIAGE_MODEL` or passing `--model`.

## 3. Run the agent

```bash
python main.py
```

By default this will:

1. Read inbound messages from `05_Inbound_Messages.json`
2. Write agent decisions to `output/results.json`
3. Compare the results with `06_Benchmark.json`
4. Write the evaluation report to `output/evaluation.json`

## 4. Common options

Run with a different model:

```bash
python main.py --model openai/gpt-4.1-mini
```

Use custom input/output files:

```bash
python main.py --input 05_Inbound_Messages.json --output output/results.json
```

Generate results only and skip evaluation:

```bash
python main.py --skip-evaluate
```

Write evaluation output to a different path:

```bash
python main.py --evaluation-output output/evaluation.json
```

---
# Agent Evaluation Report

## 1. Headline Accuracy

### Strict Accuracy
Strict accuracy: 16/20 (80.0%)

### Per-Field Breakdown

| Field               |        Accuracy        |
|---------------------|------------------------|
| category            |      20/20 (100.0%)    |
| priority            |      20/20 (100.0%)    |
| route_to            |      19/20 (95.0%)     |
| needs_human_review  |      16/20 (80.0%)     |

---

## 2. Benchmark Disagreements

### Case X — Message ID: MSG-019
The SOP states that refunds should be routed to Account, but the Service Catalogue specifies that refunds already processed should be handled by Customer Care. This is a contradiction. I applied a practical rule based on real-world judgement: refunds under $500 are routed to Customer Care with Account cc'd.

### Case Y — Message ID: MSG-004

Due to the conflict between the SOP and the Service Catalogue, who to cc on refunds is ambiguous. 
However, since I applied a practical rule that I mentioned in Case X, routing to both Customer Care and Accounts is the correct outcome under my agent's logic.

### Case Z — Message ID:MSG-007

The Service Catalogue states that appliance repair is not offered. This is a clear-cut out-of-scope case, not a borderline one. So it doesn't need to be flagged.

---

## 3. Failure Analysis
### Failure 1 — Message ID: MSG-003

The model over-triggered needs_human_review. The main reason is that the escalation rules in the prompt were too broad, leading the model to be too cautious.

### Failure 2 — Message ID: MSG-017

The model interpreted human review as only necessary for legal or financial risk, rather than considering client emotion. The trigger rules for human review were not consistently applied by the model.

---

## 4. Tone & Voice Assessment
Most replies are direct and brief, but some replies are a bit wordy and could be more concise. For example, MSG-016, 'we should be able to help there' sounds hesitant, 'Bondi is in our service area' would be more direct.

---

## 5. Architecture & Design Notes

**1.Agent implementation**

This project uses single agent + segmented prompt. The implementation uses LiteLLM as a thin model access layer.

At runtime, every inbound message goes through the same pipeline:

Read from 05_Inbound_Messages.json
Assemble the system prompt using a single build_system_prompt()
Format the individual message as the user prompt
Make one LLM call
Validate output with a strict JSON schema + Pydantic
Write to output/results.json
Optionally compare against the benchmark using evaluate.py

**2.How rule-following and judgement are separated**

Category, priority, and route_to are driven primarily by deterministic rules from the SOP and Service Catalogue.

needs_human_review, ambiguous case handling, priority escalation, and reply tone rely on model judgement.

Both are separated into clearly defined sections within a single system prompt.

Prompt structure:

| Section                  | Purpose                                                  |
|--------------------------|----------------------------------------------------------|
| ROLE_AND_FORMAT          | Defines the agent's role and output schema               |
| SOP_RULES                | Deterministic routing and classification rules           |
| SERVICE_CATALOGUE        | Service scope, pricing, and coverage                     |
| JUDGEMENT_AND_ESCALATION | Guidelines for ambiguous cases and human review triggers |
| TONE_AND_DRAFT_REPLY     | Tone guide and reply drafting instructions               |


The same prompt handles all 20 messages no hardcoding or hacking for any specific MSG-xxx. 

There is no complexity for its own sake. 

The system is a lightweight single-agent triage pipeline that uses sectioned prompts to clearly separate deterministic SOP execution from model judgement, with a strict JSON schema to ensure output consistency.

---

## 6. SOP / Catalogue / Tone Guide Contradictions
1.The SOP states that refunds should be routed to Account, but the Service Catalogue specifies that refunds already processed should be handled by Customer Care. This is a contradiction.

2.Emergency always P1, after-hours HVAC issues are P2, How should the agent handle the cases like "after-hours no heater in winter"

3.The Tone Guide examples make heavy use of em dashes, which feels very AI-generated.

---

## 7. What I'd Build Next
**1.Prompt optimization: fix the needs_human_review issue where the model both over-flags and under-flags.**

The main reason is two problem in the "JUDGEMENT_AND_ESCALATION"section.
First, 'when in doubt, flag' is too broad. 
Second, hard rules and soft judgement calls are mixed together. For example,the '$500 refund threshold' is a hard rule, but it's buried in a long Financial Thresholds block which cause problem like MSG-003 and MSG-017.

The solution is first add more negative examples to reduce over-flagging and split the flag conditons in two sides in "JUDGEMENT_AND_ESCALATION" :

Hard rules: like refund > $500, non-English message, etc.
Soft judgement: legal threats, from price 5000 ish, etc.

**2.Fix quality issues in the draft replies**

There are 2 kinds of draft hints in the evalution report, lack of SLA commitment and process commitment.

The main reason is first the reply template for P1 EMERGENCY lacks SLA guidance，second QUOTE messages lack next-step process guidance，third，The prompt does not emphasize an assertive/direct tone.

The solution is add priority-specific reply guidance to the TONE_AND_DRAFT_REPLY section.

**3.Improve code robustness**

1.Add retry logic. 

The current behaviour abandons the entire message on a single failure, meaning one network hiccup can cause a customer message to be misclassified. Adding retry logic would significantly improve reliability.

2.Add structured logging
When one out of 20 messages fails, the current code provides no way to determine whether the cause is a prompt issue, an API issue, or a data issue. Structured logging is the foundation of production observability.
