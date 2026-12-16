# Show the deployed model, warn when the template was calibrated for another

## The problem

The dashboard never says which model the stack runs. Discovery already reads the role
workloads' pod-template labels, which carry `llm-d.ai/model`, but the value is dropped:
it appears nowhere in `Stack`, the timeline response or the page. Templates, meanwhile,
carry model-specific constants (`token-aware-pd`'s `prefill.peakThroughput` 33,821 tokens/s
was measured on gpt-oss-120b; `uncached-concurrency-fc`'s on GLM-5.3), so picking a
template calibrated for another model silently draws the calibration panel's load axis in
the wrong units — "attainment by load" scatters with no shape, and nothing explains why.

## The fix

1. **Discovery captures the model** (`discover.py`): `Stack.model`, from the
   `llm-d.ai/model` pod-template label the role workloads share. Roles that disagree get
   a note. Exposed as a `model` value a template can use, and printed by `discover`.
2. **Templates declare their model** (`template.py`, template YAML): an optional
   top-level `model:` — the model the template's constants were calibrated for. Set on
   `token-aware` (Qwen3-32B), `token-aware-pd` (gpt-oss-120b), `uncached-concurrency`
   (DeepSeek-V2-Lite), `uncached-concurrency-fc` (GLM-5.3); the guide templates that pin
   no model stay unset.
3. **The dashboard shows and warns**:
   - the timeline response carries `stack.model` and `template.model`, and each
     calibration panel its `stackModel` and `templateModel`;
   - a pill next to the Stack selector shows the deployed model, and turns into a
     warning when the template's model differs;
   - the calibration panel opens with a warning box when the two differ: the load axis
     and the parameter are in the other model's units until calibrated;
   - `Setup` adds the same mismatch to its notes, so `run` prints it too.
4. **Tests**: the fake cluster's workloads carry `llm-d.ai/model=DeepSeek-V2-Lite`
   (override with `FAKE_MODEL`/`FAKE_MODELS`); CLI tests for discovery, the note and the
   template field; API tests for the timeline fields; a Playwright UI test drives the
   real page against the fake cluster and checks the pill and the calibration warning.

Nothing changes on any cluster: the label is read, never written.
