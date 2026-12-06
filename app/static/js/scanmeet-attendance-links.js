(() => {
  const translate = (id, en) => (document.documentElement.lang || 'id').startsWith('en') ? en : id;
  document.querySelectorAll('[data-sm-copy-value]').forEach(field => {
    field.value = new URL(field.value, window.location.origin).href;
  });
  document.querySelectorAll('[data-sm-copy]').forEach(button => {
    button.addEventListener('click', async () => {
      const field = document.getElementById(button.dataset.smCopy);
      const status = document.querySelector('[data-sm-copy-status]');
      if (!field || !status) return;
      try {
        await navigator.clipboard.writeText(field.value);
        status.textContent = translate('Tautan disalin.', 'Link copied.');
      } catch {
        field.focus();
        field.select();
        status.textContent = translate('Silakan salin tautan yang dipilih.', 'Copy the selected link.');
      }
    });
  });
  const summary = document.querySelector('[data-sm-public-status]');
  if (!summary) return;
  const token = window.location.hash.slice(1);
  // Preserve the fragment even for keyboard use, copy, or open in new tab.
  document.querySelectorAll('[data-sm-summary-lang]').forEach(link => {
    if (/^[A-Za-z0-9_-]{43}$/.test(token)) link.hash = token;
  });
  const unavailable = () => { summary.textContent = translate('Tautan tidak berlaku atau sudah kedaluwarsa.', 'The link is invalid or has expired.'); };
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) return unavailable();
  const options = {headers: {'X-ScanMeet-Link': token}, credentials:'omit',
    cache:'no-store', redirect:'error', referrerPolicy:'no-referrer'};
  const downloads = document.querySelector('[data-sm-public-downloads]');
  const downloadStatus = document.querySelector('[data-sm-download-status]');
  downloads.querySelectorAll('[data-sm-public-download]').forEach(button => {
    button.addEventListener('click', async () => {
      button.disabled = true;
      downloadStatus.textContent = translate('Menyiapkan unduhan…', 'Preparing download…');
      try {
        const response = await fetch(button.dataset.endpoint, options);
        if (!response.ok) throw Error();
        const objectUrl = URL.createObjectURL(await response.blob());
        const anchor = document.createElement('a');
        anchor.href = objectUrl;
        anchor.download = translate('scanmeet-ringkasan-publik.', 'scanmeet-public-summary.') + button.dataset.smPublicDownload;
        document.body.append(anchor);
        anchor.click();
        anchor.remove();
        window.setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
        downloadStatus.textContent = translate('Unduhan siap.', 'Download ready.');
      } catch {
        downloadStatus.textContent = translate('Unduhan tidak tersedia. Tautan mungkin sudah dicabut atau kedaluwarsa.', 'Download unavailable. The link may have been revoked or expired.');
      } finally {
        button.disabled = false;
      }
    });
  });
  fetch(summary.dataset.endpoint, options)
    .then(response => { if (!response.ok) throw Error(); return response.json(); })
    .then(({count_min, count_max}) => {
      if (!Number.isInteger(count_min) || count_min < 5 || count_min % 5 || count_max !== count_min + 4)
        return unavailable();
      downloads.hidden = false;
      summary.textContent = translate(
        count_min + ' hingga ' + count_max + ' peserta tercatat tersambung setidaknya sekali.',
        count_min + ' to ' + count_max + ' participants were recorded as connected at least once.');
    }).catch(unavailable);
})();
