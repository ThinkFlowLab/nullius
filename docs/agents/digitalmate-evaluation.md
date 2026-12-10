# Evaluate DigitalMate through its cloud client

Select `digitalmate@main-evaluation-v1` to use DigitalMate's installed
`dm_evaluation.acp` client. The catalogue pins the DM revision that merged
the evaluation client in openJiuwen-ai/DigitalMate#5092. The normal install
runs the product's runtime preparer. Each ACP session starts an isolated Hive
trial. DM reports committed replies and terminal status. Nullius keeps the ACP
events and passes the last distinct message to the benchmark's scorer.

For a fixed GAIA comparison, configure the dataset and model provider in
Nullius first. Use the deployment's search provider (`keenable_public` or
`keenable`) and its corresponding network access.

```sh
nullius standard run gaia digitalmate@main-evaluation-v1 --backend container \
  --dataset gaia-validation --units questions.txt --model MODEL --provider PROVIDER \
  --option search_provider=keenable_public --regression
```

`--regression` permits a comparison before port conformance.
The job records the missing proofs in `config.json`. Running a comparison
grants no port proof. To test a different DM revision, call
`evaluation_prepare.py --dm-commit SHA --source CLONE --catalogue NEW_DIRECTORY`
with Nullius on the Python path, then run with `NULLIUS_CATALOGUE=NEW_DIRECTORY`.
The caller selects the revision and the units.

Each trial with observed agent model requests writes `agent/call-events.jsonl`.
Group events by `call_id`. Match `t0` to a completed entry in `agent/calls.jsonl`.
The relay records the start of forwarding, HTTP response headers, first body
byte and end of the upstream body as it observes them. A transport error or
relay shutdown can interrupt the call. With no terminal event, the upstream
outcome is unknown. Events carry no prompt, reply or credentials.
