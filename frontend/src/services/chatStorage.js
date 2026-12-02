export function clearLegacyHistory(storage = localStorage) {
  for (const key of Object.keys(storage)) {
    if (/^medibot[_-](chats|chat[_-]?history|history)(_|$)/i.test(key)) storage.removeItem(key);
  }
}
