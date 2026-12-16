# Due Diligence RAG Architecture

The open-source due diligence agent uses local-first retrieval instead of the closed-source Gemini File Search service.

The idea is simple: keep the user's files on the local machine, build a small search index, and only send retrieved excerpts to the model provider selected by the user.

## Workflow

```text
upload files -> extract text -> chunk text -> local embeddings -> vector index -> diversified retrieval -> file-grounded findings
```

Uploaded files are always indexed. The CLI only asks for an optional extra data-room directory to pre-index before the localhost UI starts.

## Storage

- Uploaded files live under `storage/uploads`.
- Local vector indexes live under `storage/rag`.
- Both directories are ignored by Git.
- No provider API key is required for indexing.

## Embeddings

A vector store needs embeddings. This project uses `LOCAL_EMBEDDING_PROVIDER=auto` by default:

- If `sentence-transformers` is installed, it uses `sentence-transformers/all-MiniLM-L6-v2`.
- If the model is unavailable, it falls back to deterministic local hashing embeddings.

This keeps the open-source path local-first while allowing stronger semantic search when the small local model is present.

## Retrieval

Retrieval combines:

- vector similarity from local semantic embeddings or local hashing embeddings
- lexical scoring for exact file terms, names, dates, and risk phrases
- domain-specific query expansion for financial, legal, commercial, technical, HR, operations, and data-integrity coverage
- file-specific sweeps for up to the configured data-room file limit
- file diversification for broad prompts like "perform due diligence on the given documents"

The generator receives source blocks with `file_name`, `source_path`, `chunk_index`, `chunk_id`, and an excerpt. A finding must include an exact quote from its source block. If the same quote appears in multiple blocks from the file, the finding must identify the block by `chunk_id`.

## Multi-Pass Analysis

Broad report requests run a local analogue of the closed-source team architecture:

```text
Financial -> Legal -> Commercial -> Technical -> People/Governance -> Operations -> Data Integrity -> Synthesis
```

Each domain pass runs its own retrieval queries, receives a smaller domain-specific evidence set, and asks the configured provider for file-grounded findings. Findings are tagged with the domain pass, deduplicated, capped by `DUE_DILIGENCE_MAX_FINDINGS`, and then formatted into the final memo.

## Report Contract

The response formatter places chart placeholders such as `*Bar chart of risk findings by severity*` directly below Markdown tables. Each chart reads only the table immediately above it. The first column supplies labels. The second must contain a single numeric value per plotted row. The parser ignores citation markers and skips empty cells, ranges and prose.

The financial table shows each validated metric's value, unit, reporting period and source. It preserves zero values. The formatter adds a chart placeholder only when all displayed metrics share a unit.

Reports also include citation anchors such as `<c>finding-1</c>`. The backend returns a matching `citations` array, and the frontend turns those anchors into clickable badges. This is why the final report is rendered by `backend/report.py` instead of asking each LLM to invent its own report layout.

## Why Not Just Send Everything To The LLM?

For a small folder, that might work. For a real data room, it becomes expensive, slow, and easy to lose track of sources. The local RAG path gives the model a smaller evidence pack and forces each finding to name its source file.

It is not perfect. Retrieval can miss things. But the failure mode is easier to inspect: you can query the local index, check which chunks were returned, and improve the retrieval pass without rewriting the whole agent.
