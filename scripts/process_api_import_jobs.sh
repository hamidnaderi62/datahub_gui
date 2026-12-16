#!/bin/sh

# Lightweight connector worker. The API deliberately exposes job creation as
# an asynchronous endpoint; this process is the single consumer for queued
# jobs in the local Compose deployment.
set -u

poll_interval="${IMPORT_WORKER_POLL_INTERVAL:-5}"

while :; do
    job_ref="$(python manage.py shell -c "from ingestion.models import ImportJob, ModelImportJob, ModelFileSyncJob; from ingestion.model_file_sync import recover_stale_model_file_sync_jobs; recover_stale_model_file_sync_jobs(); d=ImportJob.objects.filter(status='queued').order_by('created_at').first(); m=ModelImportJob.objects.filter(status='queued').order_by('created_at').first(); f=ModelFileSyncJob.objects.filter(status='queued').order_by('created_at').first(); j=min((x for x in (d,m,f) if x),key=lambda x:x.created_at,default=None); print(('model_files:' if isinstance(j,ModelFileSyncJob) else 'model:' if isinstance(j,ModelImportJob) else 'dataset:')+str(j.pk) if j else '')" 2>/dev/null | tail -n 1 | tr -d '\r')"

    if [ -n "$job_ref" ]; then
        job_id="${job_ref#*:}"
        case "$job_ref" in
            model_files:*)
                echo "[api-worker] processing model file sync job $job_id"
                python manage.py process_model_file_sync_job --job-id "$job_id" || true
                ;;
            model:*)
                echo "[api-worker] processing model import job $job_id"
                python manage.py process_model_import_job --job-id "$job_id" || true
                ;;
            dataset:*)
                echo "[api-worker] processing dataset import job $job_id"
                python manage.py process_import_job --job-id "$job_id" || true
                ;;
            *)
                # Database migrations or shell startup may be incomplete.
                sleep "$poll_interval"
                ;;
        esac
    else
        sleep "$poll_interval"
    fi
done
