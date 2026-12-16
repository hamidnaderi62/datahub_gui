(function () {
  'use strict';
  function formatBytes(value) {
    var bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024) return Math.round(bytes) + ' B';
    var units = ['KB', 'MB', 'GB', 'TB'];
    var unit = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)) - 1, units.length - 1);
    return (bytes / Math.pow(1024, unit + 1)).toFixed(1) + ' ' + units[unit];
  }
  function refresh(row) {
    var url = row.dataset.importStatusUrl;
    if (!url) return;
    var badge = row.querySelector('[data-import-status]');
    var button = row.querySelector('.js-refresh-import');
    if (button) button.disabled = true;
    fetch(url, {headers: {'X-Requested-With': 'XMLHttpRequest'}})
      .then(function (response) { return response.json().then(function (data) { return {ok: response.ok, data: data}; }); })
      .then(function (result) {
        if (!result.ok) return;
        if (badge && result.data.status) {
          badge.textContent = result.data.status.replace('_', ' ');
          badge.className = 'ops-status status-' + result.data.status;
        }
        var error = row.querySelector('[data-import-error]');
        if (!error && result.data.error_code) {
          error = document.createElement('small');
          error.dataset.importError = 'true';
          error.className = 'text-danger';
          row.querySelector('div').appendChild(error);
        }
        if (error) error.textContent = result.data.error_code || '';
        if (row.dataset.fileSyncRow === 'true') {
          var nextStatus = result.data.status || '';
          var nextHandoff = result.data.phase === 'handoff' ? 'true' : 'false';
          if (nextStatus !== row.dataset.currentStatus || nextHandoff !== row.dataset.handoff) {
            window.location.reload();
            return;
          }
          var progress = row.querySelector('[data-import-progress]');
          var bar = row.querySelector('[data-import-progress-bar]');
          var current = row.querySelector('[data-import-current]');
          var attempts = row.querySelector('[data-import-attempts]');
          var done = Math.max(0, Number(result.data.completed_files) || 0);
          var total = Math.max(1, Number(result.data.total_files) || 1);
          if (progress) progress.textContent = row.dataset.progressLabel + ': ' + done + '/' + total + ' · ' + formatBytes(result.data.completed_bytes) + (result.data.total_bytes ? ' / ' + formatBytes(result.data.total_bytes) : '');
          if (bar) { bar.max = total; bar.value = Math.min(done, total); }
          if (attempts) attempts.textContent = result.data.attempt_count || '0';
          if (current) {
            current.textContent = result.data.current_file ? row.dataset.currentLabel + ': ' + result.data.current_file : '';
            current.hidden = !result.data.current_file;
          }
          var completedPaths = new Set(result.data.completed_paths || []);
          row.querySelectorAll('[data-file-path]').forEach(function (fileRow) {
            var fileStatus = fileRow.querySelector('[data-file-status]');
            if (!fileStatus) return;
            var filePath = fileRow.dataset.filePath;
            var isDone = completedPaths.has(filePath);
            var isActive = !isDone && nextStatus === 'running' && result.data.current_file === filePath;
            fileStatus.textContent = isDone ? row.dataset.doneLabel : isActive ? row.dataset.activeLabel : row.dataset.pendingLabel;
            fileStatus.className = 'ops-file-state' + (isDone ? ' is-done' : isActive ? ' is-active' : '');
          });
        }
        if (row.dataset.reviewReload === 'true' && /^(succeeded|failed|cancelled)$/.test(result.data.status || '')) {
          window.location.reload();
          return;
        }
        if (result.data.dataset_url && !row.querySelector('[data-import-open]')) {
          var link = document.createElement('a');
          link.href = result.data.dataset_url; link.dataset.importOpen = 'true'; link.className = 'btn btn-sm btn-label-primary'; link.textContent = 'Open'; row.appendChild(link);
        }
        if (result.data.model_review_url && !row.querySelector('[data-import-open]')) {
          var modelLink = document.createElement('a');
          modelLink.href = result.data.model_review_url;
          modelLink.dataset.importOpen = 'true';
          modelLink.className = 'btn btn-sm btn-label-primary';
          modelLink.textContent = row.dataset.openLabel || 'Review model';
          row.querySelector('.ops-import-actions').appendChild(modelLink);
        }
        if (result.data.model_file_url && !row.querySelector('[data-import-files]')) {
          var filesLink = document.createElement('a');
          filesLink.href = result.data.model_file_url;
          filesLink.dataset.importFiles = 'true';
          filesLink.className = 'btn btn-sm btn-outline-primary';
          filesLink.textContent = row.dataset.filesLabel || 'Manage files';
          row.querySelector('.ops-import-actions').appendChild(filesLink);
        }
      })
      .catch(function () {})
      .finally(function () { if (button) button.disabled = false; });
  }
  document.querySelectorAll('.js-refresh-import').forEach(function (button) {
    button.addEventListener('click', function () { refresh(button.closest('[data-import-status-url]')); });
  });
  document.querySelectorAll('form[data-confirm-message]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      if (!window.confirm(form.dataset.confirmMessage)) event.preventDefault();
    });
  });
  var sourcePicker = document.querySelector('[data-model-source-picker]');
  var transferForm = document.querySelector('[data-model-transfer-form]');
  var modelPreviewForm = document.querySelector('[data-model-preview-form]');
  if (transferForm) {
    var transferButton = transferForm.querySelector('[data-model-transfer-submit]');
    var staleNotice = transferForm.querySelector('[data-model-preview-stale]');
    var selectAll = transferForm.querySelector('[data-model-select-all]');
    var selectedCount = transferForm.querySelector('[data-model-selected-count]');
    var fileOptions = Array.from(transferForm.querySelectorAll('[data-model-file-option]'));
    var maxFiles = Math.max(1, Number(transferForm.dataset.maxFiles) || 50);
    var updateTransferState = function () {
      var selected = fileOptions.filter(function (option) { return option.checked; }).length;
      var selectable = fileOptions.slice(0, maxFiles);
      var stale = Boolean(sourcePicker && sourcePicker.value !== transferForm.dataset.previewSource);
      if (modelPreviewForm) {
        var providerInput = modelPreviewForm.querySelector('[name="provider"]');
        var modelIdInput = modelPreviewForm.querySelector('[name="provider_model_id"]');
        stale = stale || providerInput.value !== transferForm.querySelector('[name="provider"]').value ||
          modelIdInput.value !== transferForm.querySelector('[name="provider_model_id"]').value;
      }
      if (transferButton) transferButton.disabled = stale || selected === 0;
      if (staleNotice) staleNotice.hidden = !stale;
      if (selectedCount) selectedCount.textContent = String(selected);
      if (selectAll) {
        selectAll.checked = selectable.length > 0 && selectable.every(function (option) { return option.checked; });
        selectAll.indeterminate = !selectAll.checked && selected > 0;
      }
    };
    if (sourcePicker) sourcePicker.addEventListener('change', updateTransferState);
    if (modelPreviewForm) {
      modelPreviewForm.addEventListener('change', updateTransferState);
      modelPreviewForm.addEventListener('input', updateTransferState);
    }
    if (selectAll) selectAll.addEventListener('change', function () {
      var checked = selectAll.checked;
      fileOptions.forEach(function (option, index) { option.checked = checked && index < maxFiles; });
      updateTransferState();
    });
    transferForm.addEventListener('change', function (event) {
      if (!event.target.matches('[data-model-file-option]')) return;
      if (fileOptions.filter(function (option) { return option.checked; }).length > maxFiles) {
        event.target.checked = false;
      }
      updateTransferState();
    });
    updateTransferState();
  }
  document.querySelectorAll('[data-import-status-url]').forEach(function (row) {
    var status = row.querySelector('[data-import-status]');
    if ((row.dataset.fileSyncRow === 'true' && /^(queued|running)$/.test(row.dataset.currentStatus)) ||
        (status && /queued|running/i.test(status.textContent))) {
      window.setInterval(function () { refresh(row); }, 15000);
    }
  });
}());
