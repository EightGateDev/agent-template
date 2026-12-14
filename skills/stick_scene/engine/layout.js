/* stick_scene: layout of animated schemes. Pure geometry in world units (up is negative), no drawing and no DOM,
   so the same file runs in the browser (window.STICK_LAYOUT) and under node --test.
   measure(text, size) -> width in world units is passed in: the browser measures real Balsamiq Sans Bold.
   The board has its own region; the camera in scheme.js fits it to the screen and flies from card to card,
   so the board may be larger than one screen. Every card carries an icon medal on its top edge and, unless
   switched off, a little actor peeking over its top-right corner: the strip above a card (its crown) is kept free. */
(function (root, factory) {
  const L = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = L;
  } else {
    root.STICK_LAYOUT = L;
  }
})(typeof self !== 'undefined' ? self : this, function () {
  const WIDTH = 380;
  const REGION = { x0: -196, x1: 196, top: -276, bottom: -6 };
  const HEAD = 22; // the crown of a card with an actor: medal + the peeking figure
  const ICON_SIZES = [10.5, 8, 0]; // tried in turn: the board shrinks the icons before it gives up on them
  const LIMITS = { flow: [2, 6], cycle: [3, 6], tree: [2, 8], compare: [1, 5], timeline: [2, 6], funnel: [2, 5] };
  const FORMS = Object.keys(LIMITS);
  const NAMES = { flow: 'процес', cycle: 'цикл', tree: 'дерево', compare: 'порівняння', timeline: 'таймлайн', funnel: 'воронка' };
  const SIZE = 15, MIN_SIZE = 11, CHAR = 0.52;
  const VALUE_SIZE = 14;

  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const lerp = (a, b, k) => a + (b - a) * k;
  const short = (s) => (s.length > 40 ? s.slice(0, 38) + '…' : s);
  const chipOf = (r) => (r > 0 ? r + 2.6 : 0);
  const chipUp = (r) => (r > 0 ? chipOf(r) + 3 : 0); // how far a medal rises over the card's top edge

  // ------------------------------------------------------------------ icons: which drawing a label gets
  // Word-start stems (a «=» marks a whole word). The earliest match in the label wins, the longer stem on a tie:
  // «Терміново» is fire, «Термін здачі» a clock. Agents can name an icon outright or switch it off with "none".
  const ICON_KEYS = [
    ['robot', ['агент', 'бот', '=ai', '=ші', '=ии', 'штучн', 'робот', 'нейро', 'gpt', 'chatgpt', 'claude', 'асистент', 'ассистент', 'assistant']],
    ['team', ['команд', 'team', 'колектив', 'співробітн', 'сотрудник', 'колег', 'відділ', 'отдел', 'люди', 'людей', 'працівник', 'персонал', 'аудитор', 'підписник', 'подписчик', 'спільнот', 'громад', 'партнер']],
    ['person', ['клієнт', 'клиент', 'client', 'користувач', 'пользовател', 'юзер', 'user', 'покупц', 'покупець', 'покупател', 'замовник', 'заказчик', 'власник', 'владел', 'менеджер', 'manager', 'керівник', 'руководител', 'директор', '=ceo', '=лід', '=ліди', '=лида', 'людин', 'человек', 'кандидат', 'пацієнт', 'пациент', 'учень', 'студент', 'гість', 'гост', 'відвідувач', 'посетител', 'ведуч', 'експерт', 'эксперт', 'лікар', 'врач', 'тренер', 'майстер', 'мастер', 'особа']],
    ['chat', ['чат', 'chat', 'повідомл', 'сообщен', 'message', 'пише', 'пишуть', 'пишет', 'відпов', 'ответ', 'reply', 'діалог', 'диалог', 'переписк', 'телеграм', 'telegram', 'месендж', 'мессендж', 'whatsapp', 'вотсап', 'вайбер', 'viber', 'коментар', 'комментар', 'спілкув', 'общени', 'тікет', 'тикет', 'директ', '=dm', '=дм']],
    ['mail', ['лист', 'письм', 'пошт', 'почт', 'email', 'e-mail', 'імейл', 'gmail', 'розсилк', 'рассылк', 'newsletter', 'інбокс', 'inbox']],
    ['phone', ['дзвін', 'дзвон', 'звон', 'звонок', 'телефон', 'phone', 'call', 'колл', '=смс', '=sms', 'мобільн', 'мобильн', 'смартфон', 'номер', 'застосунок', 'додаток']],
    ['doc', ['документ', 'document', 'бриф', 'brief', '=тз', 'договір', 'договор', 'контракт', 'contract', 'файл', 'file', 'pdf', 'інвойс', 'invoice', '=акт', 'заявк', 'анкет', 'форм', 'папір', 'бумаг', 'специфікац', 'спецификац', 'кошторис', 'смет', 'презентац', '=кп', 'комерційн', 'коммерческ', 'рахунок']],
    ['list', ['задач', 'задан', 'таск', 'task', 'список', 'чекліст', 'чеклист', 'checklist', 'todo', 'план', 'бекло', 'backlog', 'черг', 'очеред', 'пункт', 'порядок', 'кроки', 'шаги', 'steps']],
    ['check', ['готов', 'done', 'виконан', 'выполнен', 'закри', 'закры', 'прийня', 'приня', 'підтвердж', 'подтвержд', 'схвал', 'одобр', 'погодж', 'затвердж', 'зроблен', 'сделан', '=ок', '=ok', 'перевірен', 'провере']],
    ['clock', ['=час', '=часу', '=часом', '=часи', 'дедлайн', 'deadline', 'термін', 'срок', 'годин', 'хвилин', 'минут', 'секунд', 'тайм', 'time', 'затримк', 'задержк', 'очікуван', 'ожидан', 'вчасн', 'вовремя', 'пунктуальн', 'время', 'времени']],
    ['calendar', ['календар', 'calendar', 'дата', 'дату', 'дати', 'зустріч', 'встреч', 'мітинг', 'митинг', 'meeting', '=день', '=дня', '=днів', '=дні', 'щодня', 'ежеднев', 'daily', 'тижн', 'тиждень', 'недел', 'week', 'місяц', 'месяц', 'month', 'понеділ', 'понедел', 'вівтор', 'вторник', 'середа', 'середу', 'четвер', "п'ятниц", 'пятниц', 'субот', 'неділ', 'воскрес', 'розклад', 'расписан', 'schedule', 'бронюв', 'бронир', 'booking', 'січня', 'січень', 'лютого', 'лютий', 'березня', 'березень', 'квітня', 'квітень', 'травня', 'травень', 'червня', 'червень', 'липня', 'липень', 'серпня', 'серпень', 'вересня', 'вересень', 'жовтня', 'жовтень', 'листопад', 'грудня', 'грудень']],
    ['money', ['грош', 'деньг', 'money', 'оплат', 'оплач', 'платіж', 'платеж', 'платн', 'заплат', 'сплат', 'ціна', 'ціни', 'ціну', 'цін', 'цен', 'price', 'вартіст', 'стоимост', 'cost', 'бюджет', 'budget', 'дохід', 'доход', 'income', 'виручк', 'выручк', 'прибут', 'прибыл', 'profit', 'гривн', '=грн', 'долар', 'доллар', '=usd', '$', '₴', '€', 'кошт', 'средств', 'інвест', 'инвест', 'invest', 'тариф', 'підписк', 'подписк', 'subscription', 'зарплат', 'salary', 'витрат', 'расход', 'кредит', 'борг', 'долг', 'баланс', 'balance', 'cash', 'payment', 'pay', 'продаж', 'sale', 'монет', 'coin']],
    ['chart', ['аналіт', 'аналит', 'analyt', 'статистик', 'statist', 'метрик', 'metric', 'графік', 'график', 'chart', 'звіт', 'отчет', 'отчёт', 'report', '=kpi', 'ріст', 'рост', 'зрост', 'growth', 'конверс', 'conversion', 'показник', 'показател', 'дашборд', 'dashboard', 'динамік', 'прогноз', 'forecast', 'ефективн', 'эффективн']],
    ['gear', ['налашт', 'настро', 'setting', 'setup', 'техн', 'tech', 'інтеграц', 'интеграц', 'integrat', 'автоматиз', 'automat', 'процес', 'процесс', 'process', 'систем', 'system', 'сервіс', 'сервис', 'service', '=api', 'механізм', 'механизм', 'обробк', 'обработк', 'конфіг', 'конфиг', 'config', 'оптиміз', 'оптимиз', 'модул', 'інструмент', 'инструмент', 'tool', 'ремонт', 'підключ', 'подключ', 'впровадж', 'внедр', 'деталь']],
    ['search', ['пошук', 'поиск', 'search', 'шука', 'ищ', 'знайти', 'найти', 'find', 'знаход', 'перевір', 'провер', 'аналіз', 'анализ', 'analys', 'дослідж', 'исследов', 'research', 'вивч', 'изуч', 'тест', 'test', 'моніторинг', 'мониторинг', 'monitor', 'стеж', 'следи', 'слідку', 'огляд', 'обзор', 'review', 'аудит', 'audit', 'контрол', 'control', 'нагляд', 'наблюд', 'перегляд', 'просмотр', 'розбира', 'разбира']],
    ['bulb', ['ідея', 'ідеї', 'ідей', 'ідею', 'идея', 'идеи', 'idea', 'рішен', 'решени', 'solution', 'порад', 'совет', '=tip', 'креатив', 'creative', 'придума', 'натхнен', 'вдохнов', 'insight', 'інсайт', 'концепц', 'concept', 'гіпотез', 'гипотез', 'лайфхак']],
    ['rocket', ['запуск', 'launch', 'старт', 'start', 'реліз', 'релиз', 'release', 'стартап', 'масштаб', 'scale', 'розгорт', 'развер', 'деплой', 'deploy', 'вихід', 'выход', 'буст', 'boost', 'прорив', 'прорыв']],
    ['target', ['ціль', 'цілі', 'ціллю', '=цел', 'цель', 'цели', '=мета', '=мети', '=мету', 'метою', 'goal', 'фокус', 'focus', 'таргет', 'target', 'сегмент', 'ніш', 'ниш', 'влуч', 'стратег', 'strategy', 'точність']],
    ['bell', ['нагад', 'напомин', 'remind', 'сповіщ', 'уведомл', 'notif', 'алерт', 'alert', '=пуш', 'push', 'дзвіночок', 'колокол', 'сигнал']],
    ['lock', ['безпек', 'безопасн', 'secur', 'доступ', 'access', 'парол', 'password', 'приват', 'privat', 'конфіденц', 'конфиденц', 'шифр', 'encrypt', 'логін', 'логин', 'login', 'вхід', 'вход', 'авториз', 'auth', 'секрет', 'secret']],
    ['shield', ['захист', 'защит', 'protect', 'гарант', 'guarant', 'надійн', 'надежн', 'страхув', 'страхов', 'insur', 'безпечн', 'антивірус', 'антивирус']],
    ['warning', ['помилк', 'ошибк', 'error', 'проблем', 'problem', 'ризик', 'риск', 'risk', 'увага', 'внимани', 'warning', '=баг', '=баги', '=bug', 'збій', 'збої', 'сбой', 'аварі', 'авари', 'скарг', 'жалоб', 'конфлікт', 'конфликт', 'штраф', 'небезпе', 'опасн', 'втрат', 'потер', 'загроз', 'угроз', 'фейл', 'fail']],
    ['fire', ['гаряч', 'горяч', '=hot', 'термінов', 'срочн', 'urgent', 'хайп', 'hype', 'тренд', 'trend', 'популяр', 'popular', 'вогон', 'огон', 'пожеж', 'пожар']],
    ['heart', ['здоров', 'health', 'любов', 'любл', 'love', 'лояльн', 'loyal', 'подяк', 'благодар', 'thank', 'емоці', 'эмоци', 'emotion', 'турбот', 'забот', '=care', 'догляд', 'сердц', 'серц', 'вподоб', 'лайк', 'like', 'улюблен', 'любим', 'favorite', 'добро']],
    ['star', ['якіст', 'качеств', 'quality', 'відгук', 'отзыв', 'feedback', 'рейтинг', 'rating', 'найкращ', 'лучш', '=best', '=топ', '=top', 'преміум', 'премиум', 'premium', 'зірк', 'звезд', 'star', 'оцінк', 'оценк', '=vip', 'ексклюзив', 'эксклюзив']],
    ['trophy', ['перемог', 'побед', '=win', 'успіх', 'успех', 'success', 'досягн', 'достиж', 'achiev', 'виграш', 'выигр', 'нагород', 'наград', 'award', 'результат', 'result', 'рекорд', 'record', 'чемпіон', 'чемпион', 'приз', 'prize', 'фінал', 'финал', 'кубок', 'лідер', 'лидер']],
    ['cart', ['кошик', 'корзин', 'cart', 'замовл', 'заказ', 'order', 'покупк', 'purchase', 'магазин', 'shop', 'store', 'товар', 'маркетплейс', 'marketplace', 'асортимент', 'ассортимент', 'вітрин', 'витрин', 'каталог', 'catalog', '=атб', 'сільпо', 'сильпо', 'ecommerce', 'e-commerce']],
    ['truck', ['доставк', 'delivery', 'логіст', 'логист', 'logist', "кур'єр", 'курьер', 'courier', 'перевез', 'перевоз', 'вантаж', 'груз', 'cargo', 'склад', 'warehouse', 'нова пошта', 'новая почта', 'укрпошт', 'посилк', 'посылк', 'parcel']],
    ['globe', ['сайт', 'site', 'інтернет', 'интернет', 'internet', '=web', 'онлайн', 'online', 'світ', 'мир', 'world', 'міжнарод', 'международ', 'global', 'браузер', 'browser', 'google', 'гугл', '=seo', 'домен', 'domain', 'лендінг', 'лендинг', 'landing', 'мова', 'мови', 'мовн', 'язык', 'language', 'переклад', 'перевод', 'translat']],
    ['cloud', ['хмар', 'облак', 'cloud', 'сервер', 'server', 'хостинг', 'hosting', 'зберіган', 'хранени', 'storage', 'бекап', 'бэкап', 'backup', 'синхрон', 'sync', '=vps']],
    ['database', ['база', 'бази', 'базу', 'базі', 'базой', 'базы', 'database', '=db', 'дані', 'даних', 'данн', 'data', '=crm', '=срм', 'таблиц', 'table', 'excel', 'sheets', 'облік', 'учет', 'учёт', 'реєстр', 'реестр', 'registry', 'архів', 'архив', 'archive', '=sql']],
    ['book', ['навчан', 'обучен', 'learn', 'урок', 'lesson', 'курс', 'course', 'знанн', 'знани', 'knowledge', 'інструкц', 'инструкц', 'manual', 'правил', 'rule', 'гайд', 'guide', 'книг', 'book', 'школ', 'school', 'освіт', 'образован', 'educat', 'лекці', 'лекци', 'тренінг', 'тренинг', 'training', 'вебінар', 'вебинар', 'webinar', 'методичк', 'теорі', 'теори']],
    ['home', ['=дім', '=дом', '=дома', 'вдома', '=home', 'будин', 'house', 'офіс', 'офис', 'office', 'квартир', 'apartment', 'нерухом', 'недвиж', 'оренд', 'аренд', '=rent', 'житл', 'жиль', 'кімнат', 'комнат', '=room', 'готел', 'отел', 'hotel']],
    ['pin', ['адрес', 'address', 'локац', 'location', 'місце', 'місця', 'місці', 'место', 'места', 'place', 'маршрут', 'route', 'геолок', 'geoloc', 'район', 'district', 'місто', 'міста', 'місті', 'город', 'city', 'філі', 'филиал', 'branch', 'навіга', 'навига', 'карта', 'карті', 'карте', '=map']],
    ['camera', ['фото', 'photo', 'зйомк', 'съемк', 'shoot', 'знім', 'сним', 'камер', 'camera', 'instagram', 'інстаграм', 'инстаграм', 'сторіс', 'сторис', 'stories', 'story', 'портфоліо', 'портфолио', 'portfolio', 'світлин']],
    ['video', ['відео', 'видео', 'video', 'ролик', 'youtube', 'ютуб', 'reels', 'рілс', 'рилс', 'тікток', 'тикток', 'tiktok', 'стрім', 'стрим', 'stream', 'фільм', 'фильм', 'film', 'movie', 'кліп', 'клип', 'clip', 'монтаж', 'анімац', 'анимац', 'animation', 'мульт']],
    ['megaphone', ['реклам', 'advert', '=ads', 'маркетинг', 'marketing', 'оголош', 'объявл', 'announce', 'промо', 'promo', '=smm', '=смм', 'анонс', 'просуван', 'продвиж', 'promot', 'кампані', 'кампани', 'campaign', 'піар', 'пиар', '=pr', 'бренд', 'brand', 'розголос', 'охоплен', 'охват', 'reach', 'таргетинг']],
    ['lightning', ['швидк', 'быстр', 'fast', 'quick', 'миттєв', 'мгновен', 'instant', 'енерг', 'энерг', 'energy', 'моментальн', 'блискавич', 'молниенос', 'експрес', 'экспресс', 'express', 'прискор', 'ускор', 'speed']],
    ['moon', ['тиш', 'тих', 'quiet', 'silent', '=сон', 'сонн', 'sleep', '=ніч', 'ночі', 'нічн', 'вночі', 'уночі', 'ночь', 'ночью', 'night', 'пауз', 'pause', 'неактивн', 'inactive', 'спокі', 'спокой', 'calm', 'мовч', 'молч', 'вечір', 'вечор', 'evening', 'відклад', 'отлож']],
    ['key', ['ключ', '=key', 'токен', 'token', 'відмичк', 'ліценз', 'лиценз', 'licens']],
    ['apple', ['їж', 'їда', 'їди', '=еда', '=еды', 'food', 'меню', 'menu', 'рецепт', 'recipe', 'калор', 'calor', 'обід', 'обед', 'lunch', 'сніданк', 'завтрак', 'breakfast', 'харчув', 'nutrition', 'кухн', 'кухон', 'kitchen', 'ресторан', 'restaurant', 'дієт', 'диет', 'diet', 'фрукт', 'fruit', 'овоч', 'овощ', 'vegetable', 'вітамін', 'витамин', 'білок', 'белок', 'protein', 'вечеря', 'вечері']],
    ['coffee', ['кав', 'коф', 'coffee', 'перерв', 'перерыв', '=break', 'кафе', 'cafe', '=чай', '=tea', 'брейк', 'ранок', 'ранку', 'утро', 'утром', 'morning']],
    ['car', ['авто', 'auto', 'машин', '=car', 'таксі', 'такси', 'taxi', 'водій', 'водител', 'driver', 'тачк', '=сто', 'шиномонт', 'парков', 'parking', 'пальн', 'топлив', 'fuel', 'бензин']],
    ['plane', ['подорож', 'путешеств', 'travel', 'переліт', 'перелет', 'flight', 'відпустк', 'отпуск', 'vacation', '=тур', '=тури', 'tour', 'авіа', 'авиа', 'avia', 'квиток', 'билет', 'ticket', 'літак', 'самолет', 'plane', 'поїздк', 'поездк', 'trip', 'відрядж', 'командировк', 'аеропорт', 'аэропорт', 'airport', '=віза', 'візу', 'візи', 'виза', 'visa']],
    ['flag', ['фініш', 'финиш', 'finish', 'етап', 'этап', 'stage', 'milestone', 'мілстоун', 'рубіж', 'рубеж', 'чекпоінт', 'checkpoint', 'прапор', 'флаг', 'flag']],
    ['gift', ['подарун', 'подар', 'gift', 'бонус', 'bonus', 'знижк', 'скидк', 'discount', 'акці', 'акци', 'промокод', 'promocode', 'сюрприз', 'surprise', 'кешбек', 'кэшбэк', 'cashback', 'розіграш', 'розыгрыш', 'giveaway', 'безкоштовн', 'бесплатн', '=free']],
    ['pencil', ['правк', '=edit', 'редаг', 'редакт', 'текст', 'text', 'написа', 'писати', 'писать', 'write', 'контент', 'content', '=пост', 'пости', 'посту', 'постів', 'постом', 'постинг', 'стаття', 'статті', 'статей', 'статья', 'статьи', 'article', 'копірайт', 'копирайт', 'copywrit', 'дизайн', 'design', 'чернетк', 'черновик', 'draft', 'сценар', 'script', 'малю', 'рису', 'draw', 'підпис', 'подпис', 'sign', 'нотат', 'заметк', 'note', 'оформ', 'автор', 'author', 'ескіз', 'эскиз', 'sketch', 'макет', 'мокап', 'mockup', 'прототип', 'prototype']],
    ['laptop', ["комп'ютер", 'компьютер', 'computer', 'ноутбук', 'laptop', 'програм', 'программ', 'program', '=код', '=коду', 'кодом', '=code', 'coding', 'розробк', 'разработк', 'develop', 'девелоп', '=it', '=айті', '=айти', 'софт', 'soft', 'платформ', 'platform', 'github', '=ui', '=ux', 'інтерфейс', 'интерфейс', 'interface', 'екран', 'экран', 'screen', 'верстк', 'вёрстк', 'frontend', 'backend', 'фронтенд', 'бекенд']],
    ['question', ['питан', 'вопрос', 'question', 'запит', 'запрос', 'request', '=faq', '=чому', '=почему', '=why', 'невідом', 'неизвест', 'unknown', 'сумнів', 'сомнен', 'doubt', 'загадк', '=хто', '=кто']],
    ['smile', ['задовол', 'доволь', 'satisf', 'щасл', 'счастл', 'happy', 'радіст', 'радост', '=joy', 'радий', '=рада', '=рад', 'настрій', 'настроен', 'mood', 'посміш', 'улыб', 'smile', '=вау', '=wow', 'кайф', 'весел', '=fun', 'позитив', 'positive', 'вражен', 'впечатл', 'impress']],
  ];
  const ICONS = ICON_KEYS.map(([name]) => name);
  const ICON_SET = new Set(ICONS);
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const NL = '(?<![\\p{L}\\p{N}])', NR = '(?![\\p{L}\\p{N}])';
  const ICON_RX = ICON_KEYS.map(([name, stems]) => {
    const byLen = (a, b) => b.length - a.length;
    const pre = stems.filter((s) => s[0] !== '=').sort(byLen).map(esc);
    const whole = stems.filter((s) => s[0] === '=').map((s) => s.slice(1)).sort(byLen).map(esc);
    const parts = [];
    if (whole.length) {
      parts.push(`${NL}(?:${whole.join('|')})${NR}`);
    }
    if (pre.length) {
      parts.push(`${NL}(?:${pre.join('|')})`);
    }
    return [name, new RegExp(parts.join('|'), 'u')];
  });
  function matchIcon(text) {
    const t = String(text ?? '').toLowerCase().replace(/[ʼ’`´]/g, "'");
    if (!t.trim()) {
      return null;
    }
    let best = null;
    for (const [name, rx] of ICON_RX) {
      const m = rx.exec(t);
      if (m && (!best || m.index < best.pos || (m.index === best.pos && m[0].length > best.len))) {
        best = { name, pos: m.index, len: m[0].length };
      }
    }
    return best ? best.name : null;
  }
  // In an org chart a bare name («Аня», «Іван Петренко») is a person — before the caption gets a say.
  const NAME = /^\p{Lu}[\p{Ll}'ʼ’-]+(?:\s+\p{Lu}[\p{Ll}'ʼ’-]+)?$/u;
  function pickIcon(it, o2) {
    const o = it || {};
    if (o.icon === 'none' || o.icon === false) {
      return null;
    }
    if (typeof o.icon === 'string' && ICON_SET.has(o.icon)) {
      return o.icon;
    }
    const own = matchIcon(o.text);
    if (own) {
      return own;
    }
    if (o2 && o2.names && NAME.test(String(o.text || '').trim())) {
      return 'person';
    }
    return matchIcon(o.caption) || matchIcon(o.say);
  }

  // ------------------------------------------------------------------ text
  // Greedy word wrap; null when a single word is wider than the line.
  function wrap(text, maxW, size, measure) {
    const words = String(text).trim().split(/\s+/).filter(Boolean);
    const lines = [];
    let cur = '';
    for (const w of words) {
      if (measure(w, size) > maxW) {
        return null;
      }
      const next = cur ? cur + ' ' + w : w;
      if (measure(next, size) <= maxW) {
        cur = next;
      } else {
        lines.push(cur);
        cur = w;
      }
    }
    if (cur) {
      lines.push(cur);
    }
    return lines;
  }

  // The smallest card that holds the text (shrinking the font down to minSize before giving up) and, with iconR,
  // the lower half of the icon medal that sits on its top edge.
  function fitBox(text, o, measure) {
    const opt = Object.assign({ maxLines: 3, size: SIZE, minSize: MIN_SIZE, padX: 8, padY: 6, iconR: 0, minW: 0 }, o);
    const t = String(text ?? '').trim();
    if (!t) {
      return { error: 'порожній текст' };
    }
    const chip = chipOf(opt.iconR);
    const padTop = chip ? Math.max(opt.padY, chip - 1) : opt.padY;
    for (let size = opt.size; size >= opt.minSize - 1e-9; size -= 0.5) {
      const lines = wrap(t, opt.maxW - 2 * opt.padX, size, measure);
      if (lines && lines.length <= opt.maxLines) {
        const lineH = size * 1.22;
        const tw = Math.max(...lines.map((l) => measure(l, size))) + 2 * opt.padX;
        const w = Math.min(opt.maxW, Math.max(tw, chip ? 2 * chip + 2 * opt.padX : 0, opt.minW));
        return { lines, size, lineH, w, h: padTop + lines.length * lineH + opt.padY, padY: opt.padY, padTop, iconR: opt.iconR, chip };
      }
    }
    const wide = t.split(/\s+/).find((w) => measure(w, opt.minSize) > opt.maxW - 2 * opt.padX);
    if (wide) {
      return { error: 'слово', word: wide };
    }
    const perLine = Math.max(4, Math.floor((opt.maxW - 2 * opt.padX) / (opt.minSize * CHAR)));
    return { error: 'не влазить', hint: perLine * opt.maxLines };
  }

  function node(i, kind, cx, cy, box, extra) {
    const n = Object.assign(
      { i, kind, cx, cy, x: cx - box.w / 2, y: cy - box.h / 2, w: box.w, h: box.h, lines: box.lines, size: box.size, lineH: box.lineH, padY: box.padY, padTop: box.padTop ?? box.padY, iconR: box.iconR || 0, chip: box.chip || 0, icon: null, num: null, actor: false },
      extra || {},
    );
    n.crown = n.actor ? HEAD : chipUp(n.iconR);
    return n;
  }
  const crownZone = (n) => ({ x: n.x, y: n.y - n.crown, w: n.w, h: n.crown });

  function layout(scheme, measure) {
    const s = scheme || {};
    const form = s.form;
    const fail = (msg) => ({ ok: false, errors: [msg], form, region: Object.assign({}, REGION), nodes: [], links: [], extras: {}, width: WIDTH, head: HEAD, bounds: null });
    if (!FORMS.includes(form)) {
      return fail(`невідома форма «${form}» — можна: ${FORMS.join(', ')}`);
    }
    const items = Array.isArray(s.items) ? s.items : [];
    const [lo, hi] = LIMITS[form];
    if (items.length < lo || items.length > hi) {
      return fail(`${NAMES[form]}: пунктів ${items.length}, а треба від ${lo} до ${hi} — розбий на два ролики або обʼєднай кроки`);
    }
    const empty = items.map((it, i) => (!it || typeof it.text !== 'string' || !it.text.trim() ? `пункт ${i + 1}: немає text` : null)).filter(Boolean);
    if (empty.length) {
      return Object.assign(fail(empty[0]), { errors: empty });
    }
    const icons = items.map((it) => pickIcon(it, { names: form === 'tree' }));
    const ctx = { s, items, icons, actors: s.actors !== false, measure };
    let out = null;
    for (const iconR of ICON_SIZES) {
      out = attempt(ctx, iconR);
      if (out.ok) {
        break;
      }
    }
    return out;
  }

  function attempt(ctx, iconR) {
    const out = { ok: false, errors: [], form: ctx.s.form, region: Object.assign({}, REGION), nodes: [], links: [], extras: {}, width: WIDTH, head: HEAD, iconR, bounds: null };
    const fit = (text, o, i, what) => {
      const b = fitBox(text, o, ctx.measure);
      if (b.error) {
        const label = what || `пункт ${i + 1}`;
        out.errors.push(
          b.error === 'порожній текст'
            ? `${label}: порожній текст`
            : b.error === 'слово'
              ? `${label}: слово «${short(b.word)}» задовге для свого блоку — заміни коротшим або розбий`
              : `${label}: «${short(String(text))}» не влазить — скороти до ~${b.hint} символів`,
        );
      }
      return b;
    };
    FORM_FNS[ctx.s.form](Object.assign({}, ctx, { iconR, R: out.region, fit, out }));
    out.ok = out.errors.length === 0;
    if (out.ok) {
      out.bounds = bounds(out, ctx.measure);
    }
    return out;
  }

  // Everything the camera has to show: cards with their crowns, links, axis, funnel icons and values.
  function bounds(out, measure) {
    const b = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity };
    const add = (x, y) => {
      b.x0 = Math.min(b.x0, x);
      b.y0 = Math.min(b.y0, y);
      b.x1 = Math.max(b.x1, x);
      b.y1 = Math.max(b.y1, y);
    };
    for (const n of out.nodes) {
      add(n.x, n.y - n.crown);
      add(n.x + n.w, n.y + n.h);
    }
    for (const l of out.links) {
      for (const p of l.pts) {
        add(p[0], p[1]);
      }
    }
    const ax = out.extras.axis;
    if (ax) {
      add(ax.x0, ax.y);
      add(ax.x1, ax.y);
    }
    for (const l of out.extras.levels || []) {
      add(l.cx - l.topW / 2, l.y);
      add(l.cx + l.topW / 2, l.y + l.h);
      if (l.iconR) {
        add(l.iconX - chipOf(l.iconR), l.cy - chipOf(l.iconR));
      }
      if (l.value) {
        add(l.valueX + measure(l.value, VALUE_SIZE), l.cy);
      }
    }
    return { x0: b.x0 - 4, y0: b.y0 - 4, x1: b.x1 + 4, y1: b.y1 + 4 };
  }

  function overlaps(a, b, gap) {
    return !(a.x + a.w + gap <= b.x || b.x + b.w + gap <= a.x || a.y + a.h + gap <= b.y || b.y + b.h + gap <= a.y);
  }
  // A card or its crown running into another card.
  function clash(nodes, gap) {
    for (let a = 0; a < nodes.length; a++) {
      for (let b = 0; b < nodes.length; b++) {
        if (a !== b && (overlaps(nodes[a], nodes[b], gap) || (nodes[a].crown && overlaps(crownZone(nodes[a]), nodes[b], 0)))) {
          return [a, b];
        }
      }
    }
    return null;
  }

  // ------------------------------------------------------------------ flow: steps left to right, a second row snakes back
  function flow({ items, icons, iconR, actors, R, fit, out }) {
    const n = items.length;
    const rows = n <= 3 ? 1 : 2;
    const perRow = rows === 1 ? n : Math.ceil(n / 2);
    const gapX = 30;
    const Rw = R.x1 - R.x0, Rh = R.bottom - R.top;
    const colW = (Rw - (perRow - 1) * gapX) / perRow;
    const minW = actors && iconR ? 2 * chipOf(iconR) + 32 : 0;
    const boxes = items.map((it, i) => fit(it.text, { maxW: Math.min(colW, 156), iconR, minW }, i));
    if (out.errors.length) {
      return;
    }
    const crown = actors ? HEAD : chipUp(iconR);
    const rowOf = (i) => (rows === 1 || i < perRow ? 0 : 1);
    const colOf = (i) => (rowOf(i) === 0 ? i : perRow - 1 - (i - perRow));
    const rowH = [0, 0];
    boxes.forEach((b, i) => {
      rowH[rowOf(i)] = Math.max(rowH[rowOf(i)], b.h);
    });
    let cy;
    if (rows === 1) {
      const block = crown + rowH[0];
      if (block > Rh) {
        out.errors.push('процес: забагато тексту — скороти підписи');
        return;
      }
      const y0 = R.top + (Rh - block) / 2;
      cy = [y0 + crown + rowH[0] / 2];
    } else {
      const gMin = Math.max(30, crown + 12);
      const free = Rh - crown - rowH[0] - rowH[1];
      if (free < gMin) {
        out.errors.push('процес: забагато тексту для двох рядів — скороти підписи');
        return;
      }
      const g = clamp(free * 0.6, gMin, 76);
      const y0 = R.top + (Rh - (crown + rowH[0] + g + rowH[1])) / 2;
      cy = [y0 + crown + rowH[0] / 2, y0 + crown + rowH[0] + g + rowH[1] / 2];
    }
    out.nodes = boxes.map((b, i) => node(i, 'item', R.x0 + colW / 2 + colOf(i) * (colW + gapX), cy[rowOf(i)], b, { icon: icons[i], num: i + 1, actor: actors }));
    for (let i = 0; i < n - 1; i++) {
      const a = out.nodes[i], b = out.nodes[i + 1];
      if (rowOf(i) === rowOf(i + 1)) {
        const dir = Math.sign(b.cx - a.cx);
        out.links.push({ from: i, to: i + 1, pts: [[a.cx + dir * (a.w / 2 + 5), a.cy], [b.cx - dir * (b.w / 2 + 5), b.cy]] });
      } else {
        // Down the left third of the cards: the middle of the top edge is the medal's, the corner the actor's.
        const x = Math.min(a.cx, b.cx) - Math.min(a.w, b.w) * 0.3;
        out.links.push({ from: i, to: i + 1, pts: [[x, a.y + a.h + 4], [x, b.y - 4]] });
      }
    }
  }

  // ------------------------------------------------------------------ cycle: a ring, clockwise from the top
  function cycle({ items, icons, iconR, actors, R, fit, out }) {
    const n = items.length;
    const minW = actors && iconR ? 2 * chipOf(iconR) + 32 : 0;
    const boxes = items.map((it, i) => fit(it.text, { maxW: n <= 4 ? 136 : 116, size: n <= 4 ? SIZE : 14, iconR, minW }, i));
    if (out.errors.length) {
      return;
    }
    const crown = actors ? HEAD : chipUp(iconR);
    const Rw = R.x1 - R.x0, Rh = R.bottom - R.top - crown;
    const cx = (R.x0 + R.x1) / 2, cy = R.top + crown + Rh / 2;
    const mw = Math.max(...boxes.map((b) => b.w)), mh = Math.max(...boxes.map((b) => b.h));
    const rx = Math.min(Rw / 2 - mw / 2 - 2, 150), ry = Math.min(Rh / 2 - mh / 2 - 2, 104);
    if (rx < 40 || ry < 28) {
      out.errors.push('цикл: забагато тексту — скороти підписи');
      return;
    }
    const ang = (i) => -Math.PI / 2 + (i * 2 * Math.PI) / n;
    out.nodes = boxes.map((b, i) => node(i, 'item', cx + rx * Math.cos(ang(i)), cy + ry * Math.sin(ang(i)), b, { icon: icons[i], num: i + 1, actor: actors }));
    const bad = clash(out.nodes, 6);
    if (bad) {
      out.errors.push(`цикл: пункти ${bad[0] + 1} і ${bad[1] + 1} налазять один на одного — скороти підписи`);
      return;
    }
    const inBox = (p, nd, m) => p[0] > nd.x - m && p[0] < nd.x + nd.w + m && p[1] > nd.y - nd.crown - m && p[1] < nd.y + nd.h + m;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n, a0 = ang(i), a1 = ang(i) + (2 * Math.PI) / n;
      const pts = [];
      for (let k = 0; k <= 48; k++) {
        const a = lerp(a0, a1, k / 48);
        const p = [cx + rx * Math.cos(a), cy + ry * Math.sin(a)];
        if (!inBox(p, out.nodes[i], 5) && !inBox(p, out.nodes[j], 5)) {
          pts.push(p);
        }
      }
      if (pts.length < 2) {
        const A = out.nodes[i], B = out.nodes[j];
        pts.splice(0, pts.length, [A.cx, A.cy], [B.cx, B.cy]);
      }
      out.links.push({ from: i, to: j, pts });
    }
    out.extras.center = { cx, cy, r: clamp(Math.min(rx, ry) * 0.3, 12, 24), rx, ry };
  }

  // ------------------------------------------------------------------ tree: up to three levels, parents centred over children
  function tree({ items, icons, iconR, actors, R, fit, out }) {
    const n = items.length;
    const kids = items.map(() => []);
    if (items[0].parent != null) {
      out.errors.push('пункт 1: це корінь дерева, у нього не буває parent');
      return;
    }
    for (let i = 1; i < n; i++) {
      const p = items[i].parent;
      if (!Number.isInteger(p) || p < 0 || p >= i) {
        out.errors.push(`пункт ${i + 1}: parent має бути номером пункту вище (рахуючи з 0), а не ${JSON.stringify(p)}`);
        return;
      }
      kids[p].push(i);
    }
    const depth = items.map(() => 0);
    for (let i = 1; i < n; i++) {
      depth[i] = depth[items[i].parent] + 1;
    }
    const levels = Math.max(...depth) + 1;
    if (levels > 3) {
      out.errors.push('дерево: більше трьох рівнів — залиш три або розбий на два ролики');
      return;
    }
    const leaves = (i) => (kids[i].length ? kids[i].reduce((a, k) => a + leaves(k), 0) : 1);
    const total = leaves(0);
    const Rw = R.x1 - R.x0, slot = Rw / total;
    const cxOf = [];
    const place = (i, left) => {
      if (!kids[i].length) {
        cxOf[i] = R.x0 + (left + 0.5) * slot;
        return left + 1;
      }
      let l = left;
      for (const k of kids[i]) {
        l = place(k, l);
      }
      cxOf[i] = (cxOf[kids[i][0]] + cxOf[kids[i][kids[i].length - 1]]) / 2;
      return l;
    };
    place(0, 0);
    // A box may use the space up to halfway to its neighbours on the same level (and the region edge),
    // not just its own leaf slot: a leaf on an upper level has nothing below it to collide with.
    const room = items.map((it, i) => {
      const same = items.map((_, j) => j).filter((j) => j !== i && depth[j] === depth[i]).map((j) => Math.abs(cxOf[j] - cxOf[i]));
      const edge = 2 * Math.min(cxOf[i] - R.x0, R.x1 - cxOf[i]);
      return Math.min(edge, ...same, 170);
    });
    const minW = actors && iconR ? 2 * chipOf(iconR) + 32 : 0;
    const boxes = items.map((it, i) => fit(it.text, { maxW: room[i] - 6, padX: 6, iconR, minW: Math.min(minW, room[i] - 6) }, i));
    if (out.errors.length) {
      return;
    }
    const crown = actors ? HEAD : chipUp(iconR);
    const levelH = Array.from({ length: levels }, (_, d) => Math.max(...boxes.filter((b, i) => depth[i] === d).map((b) => b.h)));
    const sumH = levelH.reduce((a, b) => a + b, 0);
    const Rh = R.bottom - R.top;
    const minGap = crown + 16;
    if (Rh < crown + sumH + minGap * (levels - 1)) {
      out.errors.push('дерево: забагато тексту по висоті — скороти підписи');
      return;
    }
    const gapY = levels > 1 ? clamp((Rh - crown - sumH) / (levels - 1 + 0.4), minGap, 74) : 0;
    let y = R.top + (Rh - (crown + sumH + gapY * (levels - 1))) / 2 + crown;
    const cyOf = [];
    for (let d = 0; d < levels; d++) {
      cyOf[d] = y + levelH[d] / 2;
      y += levelH[d] + gapY;
    }
    out.nodes = boxes.map((b, i) => node(i, 'item', cxOf[i], cyOf[depth[i]], b, { icon: icons[i], actor: actors, depth: depth[i] }));
    const bad = clash(out.nodes, 2);
    if (bad) {
      out.errors.push(`дерево: пункти ${bad[0] + 1} і ${bad[1] + 1} налазять один на одного — скороти підписи`);
      return;
    }
    for (let i = 1; i < n; i++) {
      const p = out.nodes[items[i].parent], c = out.nodes[i];
      const y0 = p.y + p.h + 3, y1 = c.y - 4;
      // The bar runs in the upper part of the gap, above the crowns of the children.
      const bar = p.y + p.h + Math.max(8, (c.y - c.crown - (p.y + p.h)) * 0.5);
      const x = c.cx - c.w * 0.3;
      const pts = Math.abs(p.cx - x) < 0.5 ? [[x, y0], [x, y1]] : [[p.cx, y0], [p.cx, bar], [x, bar], [x, y1]];
      out.links.push({ from: items[i].parent, to: i, pts });
    }
  }

  // ------------------------------------------------------------------ compare: a header of options, a row per criterion
  function compare({ s, items, iconR, actors, R, fit, out }) {
    const cols = Array.isArray(s.columns) ? s.columns.map((c) => String(c ?? '')) : [];
    if (cols.length < 2 || cols.length > 3) {
      out.errors.push('порівняння: columns — від 2 до 3 назв варіантів');
      return;
    }
    items.forEach((it, i) => {
      if (!Array.isArray(it.cells) || it.cells.length !== cols.length) {
        out.errors.push(`пункт ${i + 1}: cells має бути ${cols.length} (по одній на кожен варіант)`);
      }
      if (it.win != null && !(Number.isInteger(it.win) && it.win >= 0 && it.win < cols.length)) {
        out.errors.push(`пункт ${i + 1}: win — номер варіанта з 0 до ${cols.length - 1} або null`);
      }
    });
    if (out.errors.length) {
      return;
    }
    const colIcons = cols.map((c, k) => pickIcon({ text: c, icon: Array.isArray(s.icons) ? s.icons[k] : undefined }));
    const Rw = R.x1 - R.x0, Rh = R.bottom - R.top;
    const critW = Rw * (cols.length === 2 ? 0.34 : 0.28), colW = (Rw - critW) / cols.length, gap = 7;
    const crown = actors ? HEAD : chipUp(iconR);
    for (const size of [14, 13, 12, 11]) {
      const errsBefore = out.errors.length;
      const head = cols.map((c, k) => fit(c, { maxW: colW - gap, maxLines: 2, size: size + 1, iconR, minW: Math.min(colW - gap, actors && iconR ? 2 * chipOf(iconR) + 32 : 0) }, -1, `варіант ${k + 1}`));
      const crit = items.map((it, i) => fit(it.text, { maxW: critW - gap, size, minSize: size }, i));
      const cells = items.map((it, i) => it.cells.map((c, k) => fit(c, { maxW: colW - gap, size, minSize: size }, i, `пункт ${i + 1}, варіант ${k + 1}`)));
      if (out.errors.length > errsBefore) {
        if (size > 11) {
          out.errors.length = errsBefore;
          continue;
        }
        return;
      }
      const headH = Math.max(...head.map((b) => b.h));
      const rowH = items.map((it, i) => Math.max(crit[i].h, ...cells[i].map((b) => b.h)));
      const totalH = crown + headH + rowH.reduce((a, b) => a + b, 0) + gap * items.length;
      if (totalH > Rh) {
        if (size > 11) {
          continue;
        }
        out.errors.push('порівняння: забагато тексту — менше рядків або коротші слова');
        return;
      }
      let y = R.top + (Rh - totalH) / 2 + crown;
      const colCx = (k) => R.x0 + critW + colW * (k + 0.5);
      head.forEach((b, k) => out.nodes.push(node(-1, 'head', colCx(k), y + headH / 2, b, { col: k, icon: colIcons[k], actor: actors })));
      y += headH + gap;
      items.forEach((it, i) => {
        const cyRow = y + rowH[i] / 2;
        out.nodes.push(node(i, 'crit', R.x0 + critW / 2, cyRow, crit[i]));
        cells[i].forEach((b, k) => out.nodes.push(node(i, 'cell', colCx(k), cyRow, b, { col: k, win: it.win === k })));
        y += rowH[i] + gap;
      });
      out.extras.table = { critW, colW, cols: cols.length, x0: R.x0, colCx: cols.map((c, k) => colCx(k)) };
      return;
    }
  }

  // ------------------------------------------------------------------ timeline: one axis, labels alternate above and below
  function timeline({ items, icons, iconR, actors, R, fit, out, measure }) {
    const n = items.length;
    const Rw = R.x1 - R.x0, Rh = R.bottom - R.top;
    const alt = n > 3;
    const axisY = R.top + Rh * (alt ? 0.5 : 0.7);
    const slot = Rw / n;
    const maxW = Math.min(150, alt ? 2 * slot - 14 : slot - 12);
    const boxes = items.map((it, i) => fit(it.text, { maxW, iconR }, i));
    const whens = items.map((it, i) => (it.when ? fit(String(it.when), { maxW: slot - 4, maxLines: 1, size: 13, minSize: 10, padX: 2, padY: 2 }, i, `пункт ${i + 1} (when)`) : null));
    if (out.errors.length) {
      return;
    }
    const px = items.map((it, i) => R.x0 + slot * (i + 0.5));
    items.forEach((it, i) => {
      const up = !alt || i % 2 === 0;
      const b = boxes[i], wb = whens[i];
      const wh = wb ? wb.h : 0;
      const hasActor = actors && up;
      const crown = hasActor ? HEAD : chipUp(iconR);
      const cx = clamp(px[i], R.x0 + b.w / 2, R.x1 - b.w / 2);
      const by = up ? axisY - 10 - wh - 4 - b.h : axisY + 10 + wh + 4 + crown;
      if ((up ? by - crown : by) < R.top - 0.01 || by + b.h > R.bottom + 0.01) {
        out.errors.push(`пункт ${i + 1}: «${short(it.text)}» задовгий для таймлайну — скороти`);
        return;
      }
      out.nodes.push(node(i, 'item', cx, by + b.h / 2, b, { up, icon: icons[i], num: i + 1, actor: hasActor }));
      if (wb) {
        const wy = up ? axisY - 8 - wh : axisY + 8;
        out.nodes.push(node(i, 'when', clamp(px[i], R.x0 + wb.w / 2, R.x1 - wb.w / 2), wy + wh / 2, wb, { up }));
      }
    });
    if (!out.errors.length) {
      const bad = clash(out.nodes, 2);
      if (bad) {
        out.errors.push(`таймлайн: пункти ${out.nodes[bad[0]].i + 1} і ${out.nodes[bad[1]].i + 1} налазять один на одного — скороти підписи`);
        return;
      }
    }
    out.extras.axis = { y: axisY, x0: R.x0 + 2, x1: R.x1 - 2, points: px };
  }

  // ------------------------------------------------------------------ funnel: stacked levels that narrow downwards
  // The label sits inside its level; the icon stands to the left of it and the number to the right.
  function funnel({ items, icons, iconR, R, fit, out, measure }) {
    const n = items.length;
    const Rw = R.x1 - R.x0, Rh = R.bottom - R.top;
    const cx = (R.x0 + R.x1) / 2;
    const topW = Math.min(Rw * 0.64, 256), botW = topW * 0.36;
    const gap = 4;
    const lh = Math.min(54, (Rh - 40 - gap * (n - 1)) / n);
    const H = lh * n + gap * (n - 1);
    const y0 = R.top + 26 + (Rh - 40 - H) / 2;
    const width = (t) => lerp(topW, botW, t);
    const ir = iconR ? Math.min(iconR, 9) : 0;
    const levels = [];
    items.forEach((it, i) => {
      const y = y0 + i * (lh + gap);
      const tW = width((y - y0) / H), bW = width((y + lh - y0) / H);
      const b = fit(it.text, { maxW: bW - 14, maxLines: 2, size: 14, minSize: 10.5, padY: 3 }, i);
      if (b.error) {
        return;
      }
      if (b.h > lh + 0.01) {
        out.errors.push(`пункт ${i + 1}: «${short(it.text)}» не влазить у рівень воронки — скороти`);
        return;
      }
      const value = it.value != null && String(it.value).trim() !== '' ? String(it.value).trim() : null;
      const midW = (tW + bW) / 2;
      const lv = { i, y, h: lh, cy: y + lh / 2, topW: tW, botW: bW, cx, icon: icons[i], iconR: icons[i] ? ir : 0, iconX: cx - midW / 2 - 10 - chipOf(ir), value, valueX: cx + midW / 2 + 9 };
      if (value && lv.valueX + measure(value, VALUE_SIZE) > R.x1 + 0.01) {
        out.errors.push(`пункт ${i + 1}: значення «${short(value)}» задовге — скороти (напр. «10 тис.»)`);
        return;
      }
      out.nodes.push(node(i, 'level', cx, y + lh / 2, b, { value }));
      levels.push(lv);
    });
    out.extras.levels = levels;
  }

  const FORM_FNS = { flow, cycle, tree, compare, timeline, funnel };
  return { WIDTH, REGION, HEAD, LIMITS, FORMS, NAMES, ICONS, wrap, fitBox, layout, pickIcon, crownZone, chipOf };
});
