FROM python:3.12-slim
WORKDIR /srv/app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py models.py schemas.py stock_service.py transaction_service.py dashboard_service.py migrate_database.py ./
COPY static ./static
COPY alembic.ini ./
COPY migrations ./migrations
ENV APP_ENV=production
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
