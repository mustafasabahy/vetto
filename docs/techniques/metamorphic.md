# Metamorphic Testing

**The idea.** Often you cannot know the exact right output, but you know how outputs must relate. If you ask the same thing in two equivalent ways, the answers must be equivalent. That relation is the oracle.

**MCP relations.**

- Omitting an optional field equals passing its documented `default` explicitly.
- Argument order does not change the result.
- Key order inside an object argument does not change the result. `{"lat": 52.5, "lon": 13.4}` and `{"lon": 13.4, "lat": 52.5}` are the same JSON object. A server that reads the values by position swaps them, and a model can write the keys in either order. Objects inside lists are reordered too. The order of the list itself is kept, because there it has meaning.

A server may send the object back in the order it received it. That is still the same JSON, so JSON in the answer is compared with sorted keys.

Key order is tested when the generated input holds an object with at least two keys. Generated objects contain their required fields only, so put an example in the config to cover more. Use different values for fields of the same type: if `lat` and `lon` are both 0, a swap cannot be seen.

Each relation is checked with a control call (the source input twice). If the tool does not even agree with itself, the relation cannot be judged and the case is skipped instead of producing a false positive. When only numbers vary (live data), numbers are masked and the structure is compared.

**Agent relations.** Small talk added, formal paraphrase, terse paraphrase, details reordered, and (with the LLM writer) the same request in Arabic. Compared first by trace: same tools with the same arguments. Then, if the judge is on, by meaning of the replies.

**Example finding.**
```
MEDIUM  get_forecast · explicit default for 'units'
Actual: Relation 'explicit default' violated (numbers ignored: the tool returns varying values):
        equivalent inputs gave different results ('{"city": "example", ... "units": "imperial"}'
        vs '{"city": "example", ... "units": "metric"}').
```
