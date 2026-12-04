FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 HF_HOME=/app/.cache
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')"
# the embedding model is now baked into the image, so never contact the Hugging Face Hub after this point
ENV HF_HUB_OFFLINE=1 HF_HUB_VERBOSITY=error
# build data/army.db in its own layer so code-only changes don't re-embed everything
COPY backend/build_db.py ./backend/build_db.py
COPY backend/data/raw ./backend/data/raw
RUN cd backend && python build_db.py
COPY backend/ ./backend/
COPY frontend/ ./frontend/
CMD exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8080}
