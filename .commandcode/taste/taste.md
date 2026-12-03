# Taste

## Workflow

- Wants the plan written into a file committed in the repo (e.g. `docs/plans/<name>/plan.md`) *before* any code change, and approvals scoped explicitly to numbered plan steps rather than blanket "go ahead" ("start with 2 and 3"). Confidence: 0.7

## Python style

- Annotates local variables with explicit types, not just parameters and returns — including trivial-looking ones (`dimension: int = data.shape[1]`, `index: faiss.Index = ...`) and fully spelled-out third-party/numpy types (`np.ndarray[Any, np.dtype[np.floating[_32Bit]]]`, `df: DataFrame`). Confidence: 0.6
- Writes hex literals with uppercase digits (`0xBF58476D1CE4E5B9`, not `0xbf58476d1ce4e5b9`), including inside `np.uint64(...)` casts. Confidence: 0.6

## Tooling

- Treats the Gemini API as the production TTS engine and Gemini Omni as the video generator; engines like edge-tts are throwaway prototyping scaffolding, not something to polish or verify at length, and video is optional (story → short audiobook is the primary path). Confidence: 0.7
