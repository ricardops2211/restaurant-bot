# restaurant-bot

Bot de WhatsApp (FastAPI) que lee JSON estático de GitHub Pages generado por `restaurant-updater`.

## Env vars (Render)
- DATA_INDEX_URL  → https://<user>.github.io/restaurant-updater/index.json
- ADMIN_TOKEN     → igual al usado en el updater
- WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID, VERIFY_TOKEN

## Endpoints
- GET  /healthz
- GET  /webhook               (verify token)
- POST /webhook               (WhatsApp webhook)
- POST /admin/refresh-all     (admin_token)
