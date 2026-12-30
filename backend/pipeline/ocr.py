import io
import os
import json
import threading
from dotenv import load_dotenv
from google.cloud import vision
from google.oauth2 import service_account

load_dotenv()

_client = None
_client_lock = threading.Lock()


def _get_client():
    """The Vision client, built on first use. Building it at import needed Google credentials just to
    import this module, which broke tests, the job worker's import and any machine without them.
    Jobs run in threads, so the lock keeps two first calls from each building a client."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                client = None
                json_creds = os.environ.get("GOOGLE_CREDENTIALS")
                if json_creds:
                    try:
                        credentials = service_account.Credentials.from_service_account_info(json.loads(json_creds))
                        client = vision.ImageAnnotatorClient(credentials=credentials)
                    except Exception as e:
                        print("Failed to use GOOGLE_CREDENTIALS, falling back to application default credentials:", e)
                if client is None:
                    client = vision.ImageAnnotatorClient()
                _client = client
    return _client


def google_ocr(image_path):
    with open(image_path, "rb") as image_file:
        content = image_file.read()
    
    image = vision.Image(content=content)
    response = _get_client().text_detection(image=image)

    texts = response.text_annotations
    if not texts:
        print("No text found")
        return []

    results = []
    for text in texts[1:]:  # Skip first element
        bbox = [(v.x, v.y) for v in text.bounding_poly.vertices]
        results.append({"text": text.description, "bounding_box": bbox})
    
    return results
