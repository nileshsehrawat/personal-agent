// Runs inside one Gmail account and answers the bot when it asks for new mail. It has no timer.
// It can only read (see oauthScopes in appsscript.json) and returns the sender, subject and first words, never a whole mail.
// Paste the same key here and into MAIL_KEY on the server. Never commit it.
const KEY = 'PASTE_KEY_HERE';

const PAGE = 60;
// One-time codes stay in Gmail. A mail that matches is counted and nothing else about it is sent.
const CODE = /\botps?\b|one[- ]?time[- ]?(?:pass|pin|code|verification)|(?:verification|security|login|log-?in|sign-?in|authentication|access|confirmation|2fa)[- ]?(?:code|pin)\b|\bcode is\b|passcode|\b\d{4,8} is your\b|magic link/i;

function doPost(e) {
  let ask;
  try {
    ask = JSON.parse(e.postData.contents);
  } catch (error) {
    return answer({ ok: false, error: 'bad request' });
  }
  if (KEY.length < 32 || !ask || ask.key !== KEY) return answer({ ok: false, error: 'wrong key' });
  try {
    return answer(newMail(Number(ask.after), Number(ask.before) || 0));
  } catch (error) {
    return answer({ ok: false, error: 'gmail failed' });
  }
}

// Newest first. after and before are in seconds.
function newMail(after, before) {
  const q = 'in:inbox -from:me after:' + Math.floor(after) + (before ? ' before:' + Math.floor(before) : '');
  const found = Gmail.Users.Messages.list('me', { q: q, maxResults: PAGE });
  const mails = [];
  let codes = 0, oldest = 0;
  (found.messages || []).forEach(function (m) {
    const mail = Gmail.Users.Messages.get('me', m.id, {
      format: 'metadata', metadataHeaders: ['From', 'To', 'Subject', 'Authentication-Results']
    });
    oldest = Math.floor(Number(mail.internalDate) / 1000);
    const head = {};
    ((mail.payload && mail.payload.headers) || []).forEach(function (h) {
      const name = h.name.toLowerCase();
      if (!(name in head)) head[name] = h.value;  // the first one is Gmail's own
    });
    const subject = head.subject || '', snippet = plain(mail.snippet || '');
    if (CODE.test(subject) || CODE.test(snippet)) {
      codes += 1;
      return;
    }
    const labels = mail.labelIds || [];
    const bulk = labels.indexOf('CATEGORY_PROMOTIONS') >= 0 || labels.indexOf('CATEGORY_SOCIAL') >= 0;
    mails.push({
      id: mail.id,
      at: Number(mail.internalDate),
      from: head.from || '',
      subject: hide(subject).slice(0, 200),
      text: bulk ? '' : hide(snippet).slice(0, 250),
      bulk: bulk,
      icloud: /@(?:icloud|me|mac)\.com/i.test(head.to || ''),
      failed_check: /\bdmarc=fail\b/i.test(head['authentication-results'] || '')
    });
  });
  return { ok: true, mails: mails, codes: codes, oldest: oldest, more: Boolean(found.nextPageToken) };
}

function plain(text) {
  return text.replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}

// Links go, and of long numbers (accounts, cards, IDs, phones) only the last four digits stay
function hide(text) {
  return text.replace(/(?:https?:\/\/|www\.)\S+/gi, '[link]')
    .replace(/\d(?:[ -]?\d){7,}/g, function (n) { return '..' + n.replace(/\D/g, '').slice(-4); });
}

function answer(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}

// Run this once in the editor: it asks for permission and shows that reading works
function test() {
  const found = newMail(Date.now() / 1000 - 86400, 0);
  console.log('Works. Mails in the last day: ' + found.mails.length + ', codes left out: ' + found.codes);
  if (KEY.length < 32) console.log('KEY is not set yet: paste it at the top, then save.');
}
