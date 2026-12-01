FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.py .

EXPOSE 8000
# 单 worker + 多线程：布面状态保存在进程内存中，多 worker 会各自独立
# 导致状态不一致；应用内已用 Lock 保证线程安全，内存计算用线程即可。
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "--timeout", "60", "run:app"]
