# openSkydive

openSkydive's own bridge runs beside the unit and drives its desktop through the
[computer port](../standard.md). Prompts and tools are unedited.

- Linux x86_64 only. A first install takes up to 20 minutes, mostly downloads.
- The model must read pictures and call tools.
- Model settings: `openrouter` when the run's provider is OpenRouter, `custom`
  for any other provider or a server of your own. Nullius does not check that
  they match.
- `reasoning_effort` works with `openrouter` only.
- The product asks before some actions. Nullius answers yes and records each
  question.
- Each driver call is a step of the unit; one over 16 seconds takes more. The
  product is stopped after the last step.

The trial keeps `workspace/openskydive/result.json`: how the run ended, steps,
permissions, and `adjustments`, every difference from the product. `events.jsonl`
and `bridge.log` are beside it.

Experimental: it pins a commit that is not on openSkydive's main branch.
