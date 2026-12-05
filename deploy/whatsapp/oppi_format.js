// Presentation at the final send boundary. Does not change command aliases,
// counts, recipients, reservations, deduplication or provider outcome handling.
function formatOppiMessage(record) {
  const header = '*Junction 🧭*';
  const raw = String(record.body || '').replace(/\\n/g, '\n').replace(/\r\n/g, '\n');
  const url = raw.match(/https:\/\/docs\.google\.com\/spreadsheets\/[^\s]+/)?.[0];
  if (record.reply_type === 'pending_summary' && Number.isSafeInteger(record.pending_count)) {
    const count = record.pending_count;
    const checked = raw.match(/\*Last checked:\*\s*([^\n]+)/i)?.[1]?.trim();
    return [header, '*Job update*', `${count} AI job ${count === 1 ? 'match' : 'matches'}`,
      ...(count ? [] : ['No matches pending review.']),
      ...(url ? ['*Review jobs*\n' + url] : []),
      ...(checked ? ['Checked: ' + checked.replace(/\b(AM|PM)\b/g, p => p.toLowerCase())] : [])].join('\n\n');
  }
  let body = raw.replace(/^\s*(?:🐥\s*)?\*?OPPI\*?\s*/i, '')
    .replace(/Over to you\.?/gi, '').replace(/Ready for your review\.?/gi, '')
    .replace(/\*\*/g, '*').replace(/\n{3,}/g, '\n\n').trim();
  if (record.reply_type === 'tracker_unavailable') {
    body = body.replace(/^TRACKER UNAVAILABLE\s*/i, '');
    return header + '\n\n*Job update unavailable*\n' + body;
  }
  const lines = body.split('\n');
  const first = lines[0]?.trim();
  if (first && /^(?:\*[^*]+\*|[A-Z][A-Z ]{3,})$/.test(first)) {
    lines[0] = '*' + first.replace(/^\*|\*$/g, '').toLowerCase().replace(/^./, x => x.toUpperCase()) + '*';
    body = lines.join('\n');
  } else {
    body = '*Update*\n' + body;
  }
  return header + '\n\n' + body;
}
