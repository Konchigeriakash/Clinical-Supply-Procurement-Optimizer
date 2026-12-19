# Copilot orchestration decision

## Plain Anthropic SDK

The application sends one narrowly scoped tool schema for scenario extraction, validates its argument with Pydantic, and submits the resulting budget/month to the existing SQLite worker. A second call can explain the verified result. The application owns execution and approval. Existing pending plans are durable, and a human uses the existing approval endpoint to commit a purchase plan.

Advantages: few moving parts, the existing Anthropic adapter and job table are reused, each call has an explicit trust boundary and audit entry, and no duplicate orchestration state is introduced. Costs: the application must manage exceptions, job status and any additional conditional workflow itself.

## LangGraph

A graph could represent proposal, validation, solve, verification, explanation and approval nodes. A SQLite checkpointer could persist graph state; `interrupt()` can suspend execution until a human responds, with a stable thread ID. On resume the interrupted node runs again from its beginning, so side effects need idempotency. This is attractive if there are several branching review stages, resumable conversations, or multiple asynchronous tools. It introduces a graph runtime, checkpointer dependency and another persistent state model that must agree with procurement transactions.

## Decision

Use the existing SDK adapter with a bounded tool-call exchange and existing job table. Cocytus has a short, linear workflow with a single approval boundary, already enforced server-side through SQLite. Keep the solver, verifier and approval endpoint independent from model output. Revisit LangGraph when durable branching conversational state becomes an observed requirement. Evaluate extraction and rejection against a fixed offline mock; live-provider accuracy requires its own separately measured evaluation.

References: [Anthropic tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview), [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts), [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence).
