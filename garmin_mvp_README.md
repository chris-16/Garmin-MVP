# Garmin MVP API (Flask + garminconnect)

A lightweight Flask API that logs into Garmin Connect via the unofficial `garminconnect` library and exposes modular, category-based endpoints for fitness data.

This service is designed to be frontend-agnostic and works cleanly with tools like Lovable, React, or any HTTP client.

---

## Overview

This project acts as a backend data gateway for Garmin Connect.

- Logs into Garmin using user credentials (no storage)
- Fetches only requested data categories
- Returns clean JSON
- Can optionally return raw Garmin payloads
- Easily deployable on Railway

---

## Endpoints

GET /health  
Health check.

GET /meta  
Service metadata and available endpoints.

POST /api/fetch  
Primary endpoint. Category-based data fetching.

POST /api/sync  
Legacy compatibility endpoint.

---

## Categories

The API is controlled by passing a categories array in the request body.

### sleep_recovery
Sleep, HRV, and recovery metrics.

Methods:
- get_sleep_data(date)
- get_hrv_data(date)
- get_body_battery(date)
- get_stress_data(date)
- get_training_readiness()

### activity_training
Activities and training metrics.

Methods:
- get_activities_by_date(start_date, end_date)
- get_activity_details(activity_id)
- get_vo2max()
- get_training_status()
- get_recovery_time_data()

### health_biometrics
Health and biometric signals.

Methods:
- get_heart_rates(date)
- get_respiration_data(date)
- get_spo2_data(date)
- get_resting_heart_rate(date)
- get_stats(date)

---

## Main Endpoint: POST /api/fetch

Required:
{
  "email": "user@example.com",
  "password": "password"
}

Optional fields:
- categories
- date
- start_date
- end_date
- days_back
- include_details
- details_limit
- activity_id / activity_ids
- raw

---

## Example Requests

Sleep only:
{
  "email": "...",
  "password": "...",
  "categories": ["sleep_recovery"],
  "date": "2026-02-09"
}

Activities only:
{
  "email": "...",
  "password": "...",
  "categories": ["activity_training"],
  "start_date": "2026-02-01",
  "end_date": "2026-02-09"
}

Everything with raw data:
{
  "email": "...",
  "password": "...",
  "categories": ["sleep_recovery", "activity_training", "health_biometrics"],
  "raw": true
}

---

## Response Shape

{
  "success": true,
  "data": {
    "sleep_recovery": {...},
    "activity_training": {...},
    "health_biometrics": {...}
  },
  "raw": {...optional},
  "meta": {
    "missing": [],
    "unsupported": []
  }
}

---

## Using With Lovable

Lovable connects via HTTP POST.

URL:
https://YOUR_DOMAIN/api/fetch

Headers:
Content-Type: application/json

Body:
{
  "email": "{{email}}",
  "password": "{{password}}",
  "categories": ["sleep_recovery"]
}

---

## Deployment (Railway)

1. Create a new Python service
2. Upload the project or connect GitHub
3. Set environment variables:
   - PORT (auto)
   - CORS_ORIGIN=*
4. Start command:
   gunicorn app:app --bind 0.0.0.0:$PORT

---

## Notes

- Some Garmin metrics are device-dependent
- Missing data is reported in meta.missing
- Unsupported methods are reported in meta.unsupported
- This is expected behavior

---

## Disclaimer

This project uses an unofficial Garmin API.
Use responsibly and at your own risk.
