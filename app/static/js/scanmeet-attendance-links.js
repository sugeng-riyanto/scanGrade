(() => {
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
        status.textContent = 'Tautan disalin.';
      } catch {
        field.focus();
        field.select();
        status.textContent = 'Silakan salin tautan yang dipilih.';
      }
    });
  });
  const summary = document.querySelector('[data-sm-public-status]');
  if (!summary) return;
  const token = window.location.hash.slice(1);
  const unavailable = () => { summary.textContent = 'Tautan tidak berlaku atau sudah kedaluwarsa.'; };
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) return unavailable();
  fetch(summary.dataset.endpoint, {headers: {'X-ScanMeet-Link': token}, credentials:'omit',
    cache:'no-store', redirect:'error', referrerPolicy:'no-referrer'})
    .then(response => { if (!response.ok) throw Error(); return response.json(); })
    .then(({count_min, count_max}) => {
      if (!Number.isInteger(count_min) || count_min < 5 || count_min % 5 || count_max !== count_min + 4)
        return unavailable();
      summary.textContent = count_min + ' hingga ' + count_max + ' peserta tercatat tersambung setidaknya sekali.';
    }).catch(unavailable);
})();
