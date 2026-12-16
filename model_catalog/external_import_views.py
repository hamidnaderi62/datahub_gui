"""Signed connector endpoint for model metadata and artifact manifests."""

import hashlib
import hmac
import json
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .external_imports import ModelImportConflict, accept_model_import


@csrf_exempt
@require_POST
def receive_model_import(request):
    secret = settings.EXTERNAL_IMPORT_HMAC_SECRET
    if not secret:
        return JsonResponse({'error': 'integration_not_configured'}, status=503)
    if len(request.body) > settings.EXTERNAL_IMPORT_MAX_BODY_BYTES:
        return JsonResponse({'error': 'request_too_large'}, status=413)
    if request.content_type.lower() != 'application/json':
        return JsonResponse({'error': 'application_json_required'}, status=415)
    timestamp = request.headers.get('X-DataHub-Timestamp', '')
    try:
        request_time = int(timestamp)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'invalid_signature'}, status=401)
    if abs(int(time.time()) - request_time) > 300:
        return JsonResponse({'error': 'expired_signature'}, status=401)
    expected = hmac.new(secret.encode(), timestamp.encode('ascii') + b'.' + request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get('X-DataHub-Signature', ''), expected):
        return JsonResponse({'error': 'invalid_signature'}, status=401)
    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid_json'}, status=400)
    try:
        receipt, created = accept_model_import(payload)
    except ModelImportConflict:
        return JsonResponse({'error': 'idempotency_or_ownership_conflict'}, status=409)
    except ValidationError as exc:
        return JsonResponse({'error': 'invalid_import', 'details': exc.messages}, status=400)
    return JsonResponse({
        'request_key': receipt.request_key,
        'model_id': receipt.model_id,
        'model_version_id': receipt.model_version_id,
        'model_status': receipt.model.status,
        'version_status': receipt.model_version.status,
        'created': created,
    }, status=202 if created else 200)
