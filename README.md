# ArmySchmarmy

A Warhammer 40,000 army builder with an AI assistant, **the Servitor**. Build a list by hand with live points and
legality checks, or describe what you want ("1000 points of World Eaters, fast melee") and let the Servitor draft,
fix or review a list for you. Course project for COSC 462/661 (Generative AI & LLMs).

**Live demo:** _TBD_

## Features
- Manual list building with live points totals and rules checks (points limit, unit limits, Warlord)
- Natural-language list generation, list repair and list review, each unit choice explained from its datasheet
- Lists saved and imported locally as JSON

## How the Servitor works (RAG)
**Offline:** Wahapedia pages are scraped (Scrapy), split into ~180-word chunks, embedded with
`all-MiniLM-L6-v2`, and stored in SQLite + sqlite-vec (`backend/build_db.py`).

**Per request:**
1. **Extract:** the LLM reads faction, points, play style and owned models from the request.
2. **Retrieve:** KNN search finds the ~20 unit datasheets closest to the request.
3. **Generate:** the LLM drafts a list as schema-constrained JSON, choosing only from the retrieved units.
4. **Validate & repair:** a Python rules validator checks the draft; errors go back to the LLM (up to 4 tries).
5. **Explain:** each unit comes with a reason grounded in its datasheet text.

## Stack
| Layer | Tech |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic |
| Frontend | NiceGUI (served by the same FastAPI app) |
| Retrieval | SQLite + sqlite-vec, Sentence Transformers (MiniLM, CPU) |
| LLM | Ollama (`qwen3:8b` default; `qwen3:14b`, `gemma3:12b` selectable) |
| Data | Scrapy spiders over Wahapedia |
| Hosting | Docker, Google Cloud Run |

## Run locally
Requires Python 3.12 and [Ollama](https://ollama.com) with a model pulled (`ollama pull qwen3:8b`).
```bash
pip install -r backend/requirements.txt
(cd backend && python build_db.py)        # builds backend/data/army.db
uvicorn backend.main:app --reload         # run from the repo root
```
Open http://127.0.0.1:8000. Set `SERVITOR_MODEL` to use a different Ollama model.

With Docker/Podman: `podman build -t army-planner . && podman run --rm -p 8080:8080 army-planner`

## Sample inputs
- `2000 points of World Eaters, fast melee that charges early`
- `1000 point Black Templars list, I own a Land Raider and some Sword Brethren`
- `Build me a tanky shooting army`

## Evaluation
`evaluation/rag_evaluation.ipynb` compares RAG with a no-RAG baseline, plus chunk sizes, embedding models and LLMs.
Results are in `evaluation/results/`.

## Limitations
- Only two factions so far (Black Templars, World Eaters); data is a snapshot of Wahapedia.
- The validator covers points, unit limits and the Warlord rule, not every matched-play rule.
- Detachments are only suggested in the prompt; core rules, stratagems and enhancements are indexed but not retrieved.
- Small local models can still give weak or generic reasons; generation is slow on CPU.
