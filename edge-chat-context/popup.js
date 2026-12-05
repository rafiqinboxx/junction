const $ = id => document.getElementById(id);
async function render() {
  const data = await chrome.storage.local.get(null);
  $('connect').hidden = !!data.enabled;
  $('refresh').hidden = $('disconnect').hidden = !data.enabled;
  $('status').textContent = data.status || (data.enabled ? 'Connected. Waiting for the first read.' : 'Not connected.');
  $('error').textContent = data.lastError || '';
  $('details').textContent = `Reader build ${data.readerBuild || 'not started'}. ` + (data.lastCheck ? `Last successful check ${new Date(data.lastCheck).toLocaleString()} · ${data.lastSync?.latest_ids?.length || 0} recent chats. Source timestamps are separate from this check time.` : 'No complete message refresh yet.');
}
async function send(action) {
  const result = await chrome.runtime.sendMessage({action});
  if (result?.error) throw new Error(result.error);
  await render();
}
$('connect').addEventListener('click', async () => {
  try {
    const granted = await chrome.permissions.request({origins:['https://chatgpt.com/*', 'http://127.0.0.1/*']});
    if (!granted) throw new Error('Site access was not granted. Nothing was read.');
    await send('connect');
  } catch (error) { $('error').textContent = error.message; }
});
for (const action of ['refresh', 'disconnect']) $(action).addEventListener('click', () => send(action).catch(error => { $('error').textContent = error.message; }));
chrome.storage.onChanged.addListener(render);
$('reload').addEventListener('click', () => chrome.runtime.reload());
render();
