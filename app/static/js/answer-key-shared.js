const printReport = document.querySelector('[data-print-report]');
if (printReport) {
    printReport.hidden = false;
    printReport.addEventListener('click', () => window.print());
}
