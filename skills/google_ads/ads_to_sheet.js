/**
 * Витрати Google Ads у Google-таблицю (для вашого AI-асистента).
 *
 * Що робить: раз на запуск переписує аркуш «ads_daily» у вказаній таблиці — кампанії × дні за
 * останні 35 днів: дата, кампанія, витрати, покази, кліки, конверсії, цінність, валюта.
 * Нічого в рекламі не змінює — лише читає статистику кабінету.
 *
 * Як поставити (5 хвилин, один раз):
 *   1. Google Ads → Інструменти → Масові дії → Скрипти → «+» → Новий скрипт.
 *   2. Вставити весь цей текст, у рядку SHEET_URL — посилання на таблицю, куди писати.
 *   3. «Авторизувати» (дозволити скрипту доступ до таблиці) → «Попередній перегляд» → «Запустити».
 *   4. Розклад: «Щодня» (або «Щогодини», якщо потрібні свіжіші цифри).
 * Таблиця — та, до якої має доступ Google-акаунт, підключений до асистента.
 */
var SHEET_URL = '{{SHEET_URL}}';
var TAB = 'ads_daily';
var DAYS = 35;

function main() {
  var end = new Date();
  var start = new Date(end.getTime() - (DAYS - 1) * 24 * 3600 * 1000);
  var tz = AdsApp.currentAccount().getTimeZone();
  var from = Utilities.formatDate(start, tz, 'yyyy-MM-dd');
  var to = Utilities.formatDate(end, tz, 'yyyy-MM-dd');
  var currency = AdsApp.currentAccount().getCurrencyCode();
  var query =
    'SELECT segments.date, campaign.id, campaign.name, metrics.cost_micros, metrics.impressions, ' +
    'metrics.clicks, metrics.conversions, metrics.conversions_value FROM campaign ' +
    "WHERE segments.date BETWEEN '" + from + "' AND '" + to + "' AND metrics.impressions > 0";
  var rows = [['date', 'campaign_id', 'campaign', 'cost', 'impressions', 'clicks', 'conversions',
               'conversions_value', 'currency']];
  var it = AdsApp.search(query);
  while (it.hasNext()) {
    var r = it.next();
    rows.push([
      r.segments.date,
      String(r.campaign.id),
      r.campaign.name,
      Math.round(Number(r.metrics.costMicros || 0) / 10000) / 100,
      Number(r.metrics.impressions || 0),
      Number(r.metrics.clicks || 0),
      Number(r.metrics.conversions || 0),
      Number(r.metrics.conversionsValue || 0),
      currency
    ]);
  }
  var ss = SpreadsheetApp.openByUrl(SHEET_URL);
  var sh = ss.getSheetByName(TAB) || ss.insertSheet(TAB);
  sh.clearContents();
  sh.getRange(1, 1, rows.length, rows[0].length).setValues(rows);
  Logger.log('ads_daily: ' + (rows.length - 1) + ' рядків, ' + from + ' — ' + to);
}
