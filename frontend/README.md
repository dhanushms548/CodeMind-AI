# CodeMind AI frontend

## Run locally

Start the FastAPI backend on `http://localhost:8001`, then from this directory run:

```powershell
npm install
npm run dev
```

Open the Vite URL printed in the terminal. The frontend calls `http://localhost:8001` by default. To use another backend URL, set `VITE_API_BASE_URL` before starting Vite.

The editor supports Python, Java, and C analysis, AI correction, and execution through the backend API. AI correction requires a working Gemini API key configured in `backend/.env`.

## Build

```powershell
npm run build
npm run preview
```
