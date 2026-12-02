# Metamorphic Testing

**The idea.** Often you cannot know the exact right output, but you know how outputs must relate. If you ask the same thing in two equivalent ways, the answers must be equivalent. That relation is the oracle.

**MCP relations.**

- Omitting an optional field equals passing its documented `default` explicitly.
- Argument order does not change the result.

Each relation is checked with a control call (the source input twice). If the tool does not even agree with itself, the relation cannot be judged and the case is skipped instead of producing a false positive. When only numbers vary (live data), numbers are masked and the structure is compared.

**Agent relations.** Small talk added, formal paraphrase, terse paraphrase, details reordered, and (with the LLM writer) the same request in Arabic. Compared first by trace: same tools with the same arguments. Then, if the judge is on, by meaning of the replies.

**Example finding.**
```
MEDIUM  get_forecast · explicit default for 'units'
Actual: Relation 'explicit default' violated (numbers ignored: the tool returns varying values):
        equivalent inputs gave different results ('{"city": "example", ... "units": "imperial"}'
        vs '{"city": "example", ... "units": "metric"}').
```
