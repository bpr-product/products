"""Entry point for the extracted integration gateway (host dependencies required)."""
from source.api.MeasurementServiceAPI import app

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
