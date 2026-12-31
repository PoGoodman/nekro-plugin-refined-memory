async function runErode() {
  if (!S.chatKey) return;
  if (!confirm('立即执行一次证据衰减结算？\n\n仅结算所选频道。证据、展示分数和关系阶段均可能发生变化。')) return;
  try {
    const data = await api('/favor/erode', { method: 'POST', query: { chat_key: S.chatKey } });
    toast(`结算完成：${data.eroded || 0} 个档案证据衰减，${data.demoted || 0} 个档案关系回落`);
    await loadChannels();
  } catch (error) { toast('结算失败：' + error.message); }
}

async function runMaintain() {
  if (!S.chatKey) return;
  if (!confirm('执行记忆维护？\n\n会归档过期弱记忆并按上限裁剪超量条目。')) return;
  try {
    const data = await api('/maintenance', { method: 'POST', query: { chat_key: S.chatKey } });
    const parts = Object.entries(data || {}).map(([k, v]) => `${k} ${v}`);
    toast('维护完成：' + (parts.length ? parts.join('，') : '无需处理'));
    await loadChannels();
  } catch (error) { toast('维护失败：' + error.message); }
}

/* 多账号共用一个群时，每个账号各持一份关系档案。面板只改了一个实例，
   其它实例的空档案还是默认阶段 —— 这里一次性把它们对齐到最有信息量的那份。
   只动「阶段为默认值且零事件」的空壳，人工设过或有事件的一律不碰。 */
async function alignScopes() {
  const chat = S.chatKey, epoch = channelEpoch;
  if (!chat) return;
  let preview;
  try {
    preview = await api('/favor/align-scopes', { method: 'POST', query: { chat_key:chat, dry_run: 'true' } });
  } catch (error) { toast('预览失败：' + error.message); return; }
  if (epoch !== channelEpoch) return;
  const items = Array.isArray(preview.items) ? preview.items : [];
  if (!items.length) { toast('各实例档案已一致，无需对齐'); return; }
  const head = items.slice(0, 12).map(item => item.mode === 'profile'
    ? `  ${item.chat_key}\n    阶段一致，仅补稳定印象 / 互动基调`
    : `  ${item.chat_key}\n    ${item.from_stage} → ${item.to_stage}（对齐到 ${item.source_chat_key}）`
  ).join('\n');
  const more = items.length > 12 ? `\n  …另有 ${items.length - 12} 条` : '';
  if (!confirm(`将把 ${items.length} 个「同群其它实例」上的空档案对齐：\n\n${head}${more}\n\n只覆盖尚未被人工设定、也没有任何关系事件的档案。继续？`)) return;
  try {
    const res = await api('/favor/align-scopes', { method: 'POST', query: { chat_key:chat, dry_run: 'false' } });
    toast(`已对齐 ${res.applied || 0} 个档案`);
    await loadChannels();
  } catch (error) { toast('对齐失败：' + error.message); }
}

async function exportData() {
  try {
    if (!S.chatKey) return;
    const data = await api('/snapshot',{query:{chat_key:S.chatKey}});
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `refined-memory-export-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    toast('已导出');
  } catch (error) { toast('导出失败：' + error.message); }
}

async function wipeChannel() {
  if (!S.chatKey) { toast('请先选择频道'); return; }
  if (!confirm(`将清空「${S.chatKey}」的全部数据：\n\n`
    + '长期记忆 / 笔记 / 关键事实 / 历史画像、状态和梗概 / 好感度档案与事件流水。\n\n'
    + '此操作不可恢复，且只影响这一个频道。确定继续？')) return;
  const tail = S.chatKey.split(/[_:]/).pop() || S.chatKey;
  const typed = prompt(`二次确认：请输入 ${tail} 以继续`, '');
  if (typed === null) return;
  if (typed.trim() !== tail) { toast('输入不匹配，已取消'); return; }
  try {
    const data = await api('/reset', { method: 'POST', query: { chat_key: S.chatKey, confirm:S.chatKey } });
    const parts = Object.entries(data || {}).filter(([, v]) => v).map(([k, v]) => `${k} ${v}`);
    toast('已清空：' + (parts.length ? parts.join('，') : '该频道本来就没有数据'));
    await loadChannels();
    await refreshAll();
  } catch (error) { toast('清空失败：' + error.message); }
}

/* -------------------------------------------------------------- 页面切换 */

