#!/bin/bash
# Azure App Service startup script
mkdir -p /home/data
cd /home/site/wwwroot
pip install -r requirements.txt --quiet
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
