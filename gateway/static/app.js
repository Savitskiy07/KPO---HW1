const $ = (id) => document.getElementById(id);
const labels = {passed: 'Пройдена', failed: 'Не пройдена', error: 'Ошибка сервиса', storing: 'Сохранение', analyzing: 'Проверка'};
let retryId = null;
let loadSequence = 0;
let busy = false;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function api(url, options = {}) {
  let response;
  try { response = await fetch(url, {...options, signal: AbortSignal.timeout(60000)}); }
  catch { throw {message: 'Нет ответа от Gateway. Проверьте запуск сервисов и повторите запрос.'}; }
  const data = await response.json().catch(() => null);
  if (!response.ok) throw data?.error || {message: `Не удалось выполнить запрос: HTTP ${response.status}.`};
  return data;
}

function notice(title, text, error = false, submissionId = null) {
  $('notice').hidden = false;
  $('notice').className = error ? 'notice error' : 'notice';
  $('notice-title').textContent = title;
  $('notice-text').textContent = text;
  retryId = submissionId;
  $('notice-retry').hidden = !submissionId;
}

function setBusy(value) {
  busy = value;
  for (const button of document.querySelectorAll('#submit-button, [data-retry]')) button.disabled = value;
  $('submit-button').textContent = value ? 'Обработка…' : 'Проверить';
}

function announceResult(data) {
  notice(data.report.success ? 'Проверка пройдена' : 'Проверка не пройдена',
    `Сдача ${data.submission.id}. Нажмите на строку результата ниже, чтобы открыть отчёт.`, !data.report.success);
}

function reportCard({submission, report}) {
  const card = node('details', undefined, 'report');
  const heading = node('summary', `${submission.student_id} · ${submission.filename}`);
  heading.append(node('span', labels[submission.status], `status ${submission.status}`));
  card.append(heading, node('p', `Сдача: ${submission.id}`, 'report-meta'),
    node('p', `Задание: ${submission.assignment_id} · ${new Date(submission.created_at).toLocaleString('ru-RU')}`, 'report-meta'));
  const download = node('a', 'Скачать исходный файл');
  download.href = `/submissions/${submission.id}/artifact`;
  card.append(download);
  if (report) {
    const checks = node('ul', undefined, 'checks');
    for (const check of report.checks) {
      const item = node('li');
      item.append(node('strong', `${check.passed ? '✓' : '×'} ${check.title}`, check.passed ? 'passed' : 'failed'), node('p', check.detail));
      checks.append(item);
    }
    card.append(checks);
  } else {
    card.append(node('p', submission.error?.message || 'Проверка ещё не завершена.'));
    if (submission.status === 'error') {
      const button = node('button', 'Повторить проверку');
      button.dataset.retry = submission.id;
      button.disabled = busy;
      button.addEventListener('click', () => retry(submission.id));
      card.append(button);
    }
  }
  return card;
}

function render(data) {
  const s = data.summary;
  $('report-summary').textContent = s.total
    ? `Всего: ${s.total} · Пройдены: ${s.passed} · Не пройдены: ${s.failed} · Ошибки: ${s.error} · В процессе: ${s.pending}`
    : 'Сдач пока нет. Загрузите первую работу через форму выше.';
  $('report-list').replaceChildren(...data.submissions.map(reportCard));
}

async function refresh(preferredAssignment) {
  const sequence = ++loadSequence;
  const wanted = preferredAssignment || $('assignment-filter').value;
  $('refresh-button').disabled = true;
  try {
    const assignments = await api('/assignments');
    if (sequence !== loadSequence) return;
    $('assignment-filter').replaceChildren();
    for (const item of assignments) {
      const option = node('option', item.assignment_id);
      option.value = item.assignment_id;
      $('assignment-filter').append(option);
    }
    if (!assignments.length) {
      const option = node('option', 'Нет сдач'); option.value = '';
      $('assignment-filter').append(option);
      render({summary: {total: 0}, submissions: []});
      return;
    }
    if (assignments.some(item => item.assignment_id === wanted)) $('assignment-filter').value = wanted;
    const data = await api(`/assignments/${encodeURIComponent($('assignment-filter').value)}/reports`);
    if (sequence === loadSequence) render(data);
  } catch (error) {
    if (sequence === loadSequence) {
      $('report-list').replaceChildren();
      $('report-summary').textContent = `Результаты недоступны. ${error.message}`;
    }
  } finally {
    if (sequence === loadSequence) $('refresh-button').disabled = false;
  }
}

async function retry(id) {
  if (busy) return;
  setBusy(true);
  let assignment;
  notice('Повторная проверка', 'Выполняется запрос к сервисам.');
  try {
    const data = await api(`/submissions/${id}/retry`, {method: 'POST'});
    assignment = data.submission.assignment_id;
    announceResult(data);
  } catch (error) {
    notice('Проверку завершить не удалось', `${error.message} Если файл не был сохранён, загрузите работу заново.`, true, error.submission_id || id);
  } finally {
    await refresh(assignment);
    setBusy(false);
  }
}

$('upload-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const file = $('file').files[0];
  if (busy || !file) return;
  if (file.size > 10 * 1024 * 1024) return notice('Файл слишком большой', 'Допустимый размер — до 10 МБ.', true);
  const assignment = $('assignment').value.trim();
  const body = new FormData(event.currentTarget);
  setBusy(true);
  notice('Работа отправляется на проверку', 'Файл сохраняется, затем формируется отчёт.');
  try {
    announceResult(await api('/submissions', {method: 'POST', body}));
    $('file').value = '';
  } catch (error) {
    notice('Проверку завершить не удалось', error.message, true, error.submission_id);
  } finally {
    await refresh(assignment);
    setBusy(false);
  }
});
$('assignment-filter').addEventListener('change', () => refresh());
$('refresh-button').addEventListener('click', () => refresh());
$('notice-retry').addEventListener('click', () => retry(retryId));
refresh();
