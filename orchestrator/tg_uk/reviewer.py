"""Ukrainian for the reviewer's messages, lines and answers (orchestrator/reviewer)."""
from __future__ import annotations

TEXTS: dict[str, str] = {
    # messages.py: the review and re-check messages
    '[{scope}] Review of PR {ref} "{title}"{ticket}': '[{scope}] Рев\'ю PR {ref} "{title}"{ticket}',
    "head {head} · {files} · {candidates} → {confirmed} confirmed · {questions} · {preexisting} pre-existing"
    " · {dropped} dropped":
        "коміт {head} · {files} · {candidates} → підтверджено: {confirmed} · {questions}"
        " · наявних раніше: {preexisting} · відкинуто: {dropped}",
    "Suggested: {event} — {reason}": "Пропоную: {event} — {reason}",
    "Already posted at this head: {comments}": "Уже опубліковано на цьому коміті: {comments}",
    "Already posted at this head: {comments} and the Summary":
        "Уже опубліковано на цьому коміті: {comments} і Summary",
    "Dropped: {dropped}": "Відкинуто: {dropped}",
    "No findings.": "Зауважень немає.",
    'Reply to this message: "post 1 2 4 approve" · "text 2" · "edit 2: …" · "review again"':
        'Відповідайте на це повідомлення: "post 1 2 4 approve" · "text 2" · "edit 2: …" · "review again"',
    'Reply to this message: "post 1 2 4 approve" · "text 2" · "edit 2: …" · "review again" · "fix"':
        'Відповідайте на це повідомлення: "post 1 2 4 approve" · "text 2" · "edit 2: …" · "review again" · "fix"',
    '[{scope}] Re-check of PR {ref} "{title}"': '[{scope}] Повторна перевірка PR {ref} "{title}"',
    "head {head} · {replies}": "коміт {head} · {replies}",
    'Reply to this message: "post replies {numbers}" · "text {first}"':
        'Відповідайте на це повідомлення: "post replies {numbers}" · "text {first}"',
    "No replies drafted.": "Чернеток відповідей немає.",
    '[{scope}] Threads on your PR {ref} "{title}"': '[{scope}] Треди у вашому PR {ref} "{title}"',
    "head {head} · {replies} · {change}": "коміт {head} · {replies} · {change}",
    "fix: {files}, +{added} −{deleted} — not built or tested here":
        "виправлення: {files}, +{added} −{deleted} — тут не зібрано й не протестовано",
    "fix: {files}, +{added} −{deleted} — lint passed, not built or tested here":
        "виправлення: {files}, +{added} −{deleted} — лінт пройдено, тут не зібрано й не протестовано",
    "fix: {files}, +{added} −{deleted} — lint passed on its changes ({findings} elsewhere), not built or tested here":
        "виправлення: {files}, +{added} −{deleted} — лінт пройдено на його змінах ({findings} поза ними), тут не "
        "зібрано й не протестовано",
    "no code change": "код не змінено",
    '[{scope}] Self-review findings on your PR {ref} "{title}"':
        '[{scope}] Зауваження самоперевірки у вашому PR {ref} "{title}"',
    "head {head} · {findings} · {change}": "коміт {head} · {findings} · {change}",
    'Protected files in the fix ({paths}): Cleave pushes it only on "push anyway".':
        'Захищені файли у виправленні ({paths}): Cleave запушить його лише на "push anyway".',
    'Lint failed on the fix: {why}. Cleave pushes it only on "push anyway".':
        'Лінт виправлення не пройшов: {why}. Cleave запушить його лише на "push anyway".',
    "Lint not run on the fix: {why}": "Лінт виправлення не запускався: {why}",
    "Lint findings elsewhere:": "Зауваження лінту поза змінами виправлення:",
    "Push + reply all": "Push + відповісти всім",
    "Push": "Push",
    "Diff": "Diff",
    "Push anyway + reply all…": "Push попри все + відповісти всім…",
    "Push anyway…": "Push попри все…",
    "Reply all": "Відповісти всім",
    "Comment": "Коментувати",
    "Approve": "Схвалити",
    "Request changes": "Запросити зміни",
    "request changes (GitLab: posted as comments)": "запросити зміни (GitLab: буде опубліковано коментарями)",
    'Cleave does not post Request changes on GitLab: reply "post …" to comment.':
        'Cleave не публікує запит змін у GitLab: відповідайте "post …", щоб коментувати.',
    "Reply to this message: {commands}": "Відповідайте на це повідомлення: {commands}",
    "… {lines} — the full report is on the dashboard": "… ще {lines} — повний звіт на дашборді",

    # lines.py: names of job kinds and turn actions
    "review": "рев'ю",
    "recheck": "повторна перевірка",
    "address": "обробка тредів",
    "findings": "виправлення зауважень",
    "edit": "редагування",
    "draft": "чернетка",

    # lines.py: the poll's and the runner's lines
    "[{scope}] {ref}: replies in {threads} thread(s) — handle them locally · {url}":
        "[{scope}] {ref}: відповіді в тредах ({threads}) — обробіть їх локально · {url}",
    "[{scope}] {ref}: your turn — {action} · {url}": "[{scope}] {ref}: ваша черга — {action} · {url}",
    "replies in {threads} thread(s) — handle them locally":
        "відповіді в тредах ({threads}) — обробіть їх локально",
    "your turn — {action}": "ваша черга — {action}",
    "[{scope}] {ref} is large ({files} files) — no automatic review · {url}":
        "[{scope}] {ref} великий (файлів: {files}) — без автоматичного рев'ю · {url}",
    "[{scope}] readiness command failed: {reason}. Keeping the last board; next try in {minutes} min.":
        "[{scope}] команда readiness не спрацювала: {reason}. Лишаю останню дошку; наступна спроба через {minutes} хв.",
    "[{scope}] poll failed: {reason}. Keeping the last board; next try in {minutes} min.":
        "[{scope}] опитування не вдалося: {reason}. Лишаю останню дошку; наступна спроба через {minutes} хв.",
    "[{scope}] reviews are off: {doc} is not on {base}.": "[{scope}] рев'ю вимкнено: {doc} немає в {base}.",
    "[{scope}] {ref}: {kind} failed — {reason}": "[{scope}] {ref}: збій ({kind}) — {reason}",
    "[{scope}] {ref}: {kind} deferred — usage limit reached; next try at {at} UTC":
        "[{scope}] {ref}: відкладено ({kind}) — вичерпано ліміт використання; наступна спроба о {at} UTC",
    "[reviewer] claude is not logged in on the host. Log in from a GUI Terminal (run claude, then /login); reviews"
    " wait until then.":
        "[reviewer] claude на хості не залогінений. Увійдіть із графічного Terminal (запустіть claude, потім /login);"
        " доти рев'ю чекають.",
    '[{scope}] The "{section}" section of {doc} changed on the base branch: check that Cleave\'s Prepare still'
    " matches it.":
        '[{scope}] Розділ "{section}" у {doc} змінився в базовій гілці: перевірте, чи Prepare у Cleave досі йому'
        " відповідає.",

    # lines.py: answers about a job's state
    "Outdated: there is a review of a newer head. Nothing was done.":
        "Застаріло: є рев'ю новішого коміту. Нічого не зроблено.",
    "Outdated: there is a newer review. Nothing was done.": "Застаріло: є новіше рев'ю. Нічого не зроблено.",
    "Outdated: this report no longer matches the PR ({reason}). Nothing was done.":
        "Застаріло: цей звіт більше не відповідає PR ({reason}). Нічого не зроблено.",
    'This job ended {state}: only "review again" and "skip" work here. Nothing was done.':
        'Ця задача завершилась зі станом {state}: тут діють лише "review again" і "skip". Нічого не зроблено.',
    'Not understood; nothing was done. Reply like "post replies 1 3", "text 1" or "review again".':
        'Не зрозумів; нічого не зроблено. Відповідайте, наприклад, "post replies 1 3", "text 1" або "review again".',
    'Not understood; nothing was done. Reply like "push", "diff" or "again: …".':
        'Не зрозумів; нічого не зроблено. Відповідайте, наприклад, "push", "diff" або "again: …".',
    'Not understood; nothing was done. Reply like "push", "post all", "text 2", "diff" or "again: …".':
        'Не зрозумів; нічого не зроблено. Відповідайте, наприклад, "push", "post all", "text 2", "diff"'
        ' або "again: …".',
    'Not understood; nothing was done. Reply like "post 1 2 4 approve", "text 2", "edit 2: …", "draft 7" or'
    ' "review again".':
        'Не зрозумів; нічого не зроблено. Відповідайте, наприклад, "post 1 2 4 approve", "text 2", "edit 2: …",'
        ' "draft 7" або "review again".',

    # lines.py and posting.py: posting
    "PR {ref} is closed: nothing posted.": "PR {ref} закрито: нічого не опубліковано.",
    'Head moved ({old} → {new}): nothing posted. Reply "review again" for a review of the new head.':
        'Head змістився ({old} → {new}): нічого не опубліковано. Відповідайте "review again", щоб отримати рев\'ю'
        " нового коміту.",
    'You already submitted a review on this PR after the report ({when}): nothing posted. Add "anyway" to your'
    " reply to post regardless.":
        "Ви вже надіслали рев'ю цього PR після звіту ({when}): нічого не опубліковано. Щоб опублікувати попри це,"
        ' додайте до відповіді "anyway".',
    '#{number}: its text {problem}: nothing posted. Fix it with "edit {number}: …".':
        '#{number}: його текст {problem}: нічого не опубліковано. Виправте через "edit {number}: …".',
    "#{number}: its text {problem}: nothing posted. A re-check reply cannot be edited here: answer that thread on"
    " {forge} yourself.":
        "#{number}: його текст {problem}: нічого не опубліковано. Відповідь повторної перевірки тут не редагується:"
        " дайте відповідь у цьому треді на {forge} самі.",
    "Not posted on {ref}: {why}.": "Не опубліковано в {ref}: {why}.",
    '#{number}: its text {problem}: nothing posted. Reply "again: …" to have it rewritten.':
        '#{number}: його текст {problem}: нічого не опубліковано. Відповідайте "again: …", щоб його переписали.',
    '#{n} reports a fix that is not pushed: reply "push" first. Nothing was done.':
        '#{n} повідомляє про виправлення, яке не запушено: спершу відповідайте "push". Нічого не зроблено.',
    '#{n} reports a fix that is not pushed: reply "push anyway" first. Nothing was done.':
        '#{n} повідомляє про виправлення, яке не запушено: спершу відповідайте "push anyway". Нічого не зроблено.',
    "Nothing left to post on {ref} at {head}: what you named is already posted.":
        "У {ref} на {head} публікувати нічого: усе, що ви назвали, вже опубліковано.",
    'The Summary already landed at {ref} at {head}: add "no summary". Nothing was done.':
        'Summary вже опубліковано в {ref} на {head}: додайте "no summary". Нічого не зроблено.',
    "inline": "інлайн",
    "moved anchor": "прив'язку зміщено",
    "in the review body": "у тексті рев'ю",
    "in the body note": "у загальному коментарі",
    "already posted, skipped": "уже опубліковано, пропущено",
    "Posted on {ref} at {head} — {event}, {reviews}: {urls}":
        "Опубліковано в {ref} на {head} — {event}, {reviews}: {urls}",
    "Summary only": "Лише Summary",
    "Posted replies on {ref}:": "Відповіді в {ref} опубліковано:",
    "replies {numbers} posted": "відповіді {numbers} опубліковано",
    "Partly posted replies on {ref} — {why}.": "Відповіді в {ref} опубліковано частково — {why}.",
    "Check the PR on {forge} before posting again: {url}": "Перевірте PR на {forge}, перш ніж публікувати знову: {url}",
    'Reply "{retry}" to post the rest.': 'Відповідайте "{retry}", щоб опублікувати решту.',
    "Left out {numbers}: their threads were resolved on {forge} after the replies were drafted.":
        "Пропущено {numbers}: їхні треди закрили на {forge} уже після того, як відповіді було підготовлено.",
    "Nothing posted on {ref}: the threads of {numbers} were resolved on {forge} after the replies were drafted.":
        "У {ref} нічого не опубліковано: треди {numbers} закрили на {forge} уже після того, як відповіді було"
        " підготовлено.",
    "Nothing posted on {ref}: the replies tool has nothing to post, but {forge} does not show everything posted"
    " ({why}). Check the PR on {forge}: {url}":
        "У {ref} нічого не опубліковано: інструменту відповідей нічого публікувати, але {forge} показує не все як"
        " опубліковане ({why}). Перевірте PR на {forge}: {url}",
    "Nothing posted on {ref}: Cleave finds nothing to post, but {forge} does not show everything posted ({why})."
    " Check the PR on {forge}: {url}":
        "У {ref} нічого не опубліковано: Cleave не знаходить, що публікувати, але {forge} показує не все як"
        " опубліковане ({why}). Перевірте PR на {forge}: {url}",
    "none": "жодного",
    "Partly posted on {ref} at {head}: batch {batches} of {total} landed ({urls}); landed {landed}; not landed"
    " {missing} — {why}.":
        "Опубліковано частково в {ref} на {head}: пройшла партія {batches} з {total} ({urls}); пройшли {landed};"
        " не пройшли {missing} — {why}.",
    "The tool also reports batch {batches} posted, which {forge} does not show: check the PR on {forge}.":
        "Інструмент також повідомляє, що опубліковано партію {batches}, але {forge} її не показує: перевірте PR на"
        " {forge}.",
    "Partly posted on {ref} at {head}: note {batches} of {total} landed ({urls}); landed {landed}; not landed"
    " {missing} — {why}.":
        "Опубліковано частково в {ref} на {head}: пройшов коментар {batches} з {total} ({urls}); пройшли {landed};"
        " не пройшли {missing} — {why}.",
    "Cleave also posted note {batches}, which {forge} does not show: check the PR on {forge}.":
        "Cleave також опублікував коментар {batches}, але {forge} його не показує: перевірте PR на {forge}.",
    "{forge} refused the note of {numbers}, so Cleave does not try it again: post it on {forge} yourself.":
        "{forge} відхилив коментар {numbers}, тож Cleave не пробуватиме його знову: опублікуйте його на {forge}"
        " самі.",
    "{forge} did not answer the note of {numbers}, which may still land, so Cleave does not try it again: check the"
    " PR on {forge} before you post it yourself.":
        "{forge} не відповів на коментар {numbers}, який ще може з'явитися, тож Cleave не пробуватиме його знову:"
        " перевірте PR на {forge}, перш ніж публікувати його самі.",
    "Posting on {ref} ran, but {forge} does not show it as planned ({why}). Check the PR on {forge} before posting"
    " again: {url}":
        "Публікацію в {ref} виконано, але {forge} показує її не так, як планувалося ({why}). Перевірте PR на"
        " {forge}, перш ніж публікувати знову: {url}",
    "Already approved {ref} at {head}. Nothing was done.": "{ref} уже схвалено на {head}. Нічого не зроблено.",
    'An approve of {ref} at {head} may have landed: check the PR, then add "anyway" to your reply to approve'
    " again. Nothing was done.":
        "Схвалення {ref} на {head}, можливо, вже пройшло: перевірте PR, а щоб схвалити ще раз, додайте до"
        ' відповіді "anyway". Нічого не зроблено.',
    "Posting on {ref} ran, but {forge} could not be read to check it ({error}). Check the PR before posting"
    " again: {url}":
        "Публікацію в {ref} виконано, але {forge} не вдалося прочитати для перевірки ({error}). Перевірте PR,"
        " перш ніж публікувати знову: {url}",
    "Approved {ref} at {head} without a body: {url}": "Схвалено {ref} на {head} без тексту: {url}",
    "{event} posted": "{event} опубліковано",
    "{forge} could not be read for {ref} ({error}): nothing posted.":
        "Не вдалося прочитати {forge} для {ref} ({error}): нічого не опубліковано.",
    "Posting on {ref} ran, but stopped on an internal error ({name}): it may have landed. Check the PR before"
    " posting again.":
        "Публікацію в {ref} запущено, але вона зупинилася на внутрішній помилці ({name}): можливо, щось уже"
        " опубліковано. Перевірте PR, перш ніж публікувати знову.",
    "Not a post command. Nothing was done.": "Це не команда публікації. Нічого не зроблено.",
    "#{n} cannot be posted: {why}. Nothing was done.": "#{n} не можна опублікувати: {why}. Нічого не зроблено.",
    "Posting stopped on an internal error ({name}); check the PR before posting again.":
        "Публікація зупинилася на внутрішній помилці ({name}); перевірте PR, перш ніж публікувати знову.",
    "Waiting for the first poll: nothing posted.": "Чекаю на перше опитування: нічого не опубліковано.",
    "The report changed while posting (an edit landed): look at it again and reply. Nothing was done.":
        "Звіт змінився під час публікації (застосовано правку): перегляньте його ще раз і відповідайте. Нічого не"
        " зроблено.",
    "Prepare's threads snapshot is not in this job's copy: nothing posted.":
        "Знімка тредів від Prepare немає в копії цієї задачі: нічого не опубліковано.",
    " · resolved (reply not seen on {forge}: resolved threads are not listed)":
        " · тред закрито (відповіді на {forge} не видно: закриті треди не показуються)",
    "{n}: answered {url}": "{n}: відповідь {url}",
    "{n}: resolved": "{n}: тред закрито",
    "{n}: replied {url}": "{n}: відповідь у треді {url}",
    "{n}: already posted": "{n}: уже опубліковано",
    "#{n}: your reply is in thread {thread}; resolve it on {forge} yourself.":
        "#{n}: ваша відповідь є в треді {thread}; закрийте його на {forge} самі.",
    "#{n}: thread {thread} was resolved, but the tool reports no reply in it; reply on {forge} yourself if it is"
    " missing.":
        "#{n}: тред {thread} закрито, але інструмент не повідомляє про відповідь у ньому; якщо її немає,"
        " відповідайте на {forge} самі.",
    "#{n}: thread {thread} was resolved, but Cleave posted no reply in it; reply on {forge} yourself if it is"
    " missing.":
        "#{n}: тред {thread} закрито, але Cleave не опублікував у ньому відповіді; якщо її немає, відповідайте на"
        " {forge} самі.",
    "#{n}: thread {thread} was resolved, but the reply in it is not seen; reply on {forge} yourself if it is"
    " missing.":
        "#{n}: тред {thread} закрито, але відповіді в ньому не видно; якщо її немає, відповідайте на {forge} самі.",
    "The tool exited {code}, but {forge} shows everything posted.":
        "Інструмент завершився з кодом {code}, але {forge} показує, що все опубліковано.",
    "Cleave stopped on: {why}, but {forge} shows everything posted.":
        "Cleave зупинився: {why}, але {forge} показує, що все опубліковано.",
    "The tool's output was not understood ({unknown}), but {forge} shows everything posted.":
        "Вивід інструмента не вдалося розібрати ({unknown}), але {forge} показує, що все опубліковано.",
    'Reply "approve no summary" to approve without a body.':
        'Відповідайте "approve no summary", щоб схвалити без тексту.',

    # lines.py: edit and draft results, interrupted posts
    "[{scope}] {ref}: new text (nothing posted)": "[{scope}] {ref}: новий текст (нічого не опубліковано)",
    'Reply "post {n}" to post it, or "edit {n}: …" again.':
        'Відповідайте "post {n}", щоб опублікувати, або знову "edit {n}: …".',
    "[{scope}] {ref}: drafted as a question (nothing posted)":
        "[{scope}] {ref}: чернетка питання (нічого не опубліковано)",
    'Reply "post {n}" to post it.': 'Відповідайте "post {n}", щоб опублікувати.',
    "[{scope}] {ref}: {kind} of {n} failed — {reason}": "[{scope}] {ref}: збій ({kind} {n}) — {reason}",
    "({forge} gets the English text.)": "(На {forge} піде англійський текст.)",
    '[{scope}] {ref}: a post of replies{named} was interrupted by a restart. Check the PR, then reply "post'
    ' replies …" with the ones {forge} does not show.':
        '[{scope}] {ref}: публікацію відповідей{named} перервав перезапуск. Перевірте PR, потім відповідайте'
        ' "post replies …" з тими, яких {forge} не показує.',
    '[{scope}] {ref}: a post was interrupted by a restart. Check the PR, then reply "post …" again with'
    ' "anyway": what landed is skipped.':
        '[{scope}] {ref}: публікацію перервав перезапуск. Перевірте PR, потім знову відповідайте "post …" з'
        ' "anyway": те, що вже пройшло, буде пропущено.',
    '[{scope}] {ref}: a push was interrupted by a restart. Check the PR\'s commits, then reply "push" again if'
    ' the fix is not there.':
        '[{scope}] {ref}: пуш перервав перезапуск. Перевірте коміти PR, потім знову відповідайте "push", якщо'
        ' виправлення там немає.',

    # lines.py and posting.py: the push of an address job's fix
    "This job changed no code: nothing to push.": "Ця задача не змінила коду: пушити нічого.",
    'The fix touches protected files ({paths}): Cleave pushes it only on "push anyway". Nothing was done.':
        'Виправлення зачіпає захищені файли ({paths}): Cleave пушить його лише на "push anyway".'
        " Нічого не зроблено.",
    'The fix failed lint: Cleave pushes it only on "push anyway". Nothing was done.':
        'Виправлення не пройшло лінт: Cleave пушить його лише на "push anyway". Нічого не зроблено.',
    "Already pushed as {sha}. Nothing was done.": "Уже запушено як {sha}. Нічого не зроблено.",
    "the patch is not in this job's copy": "патча немає в копії цієї задачі",
    'Head moved ({old} → {new}): nothing pushed. Reply "again" for a new run on the new head.':
        'Коміт змінився ({old} → {new}): нічого не запушено. Відповідайте "again" для нового запуску на новому'
        ' коміті.',
    "The PR's branch is in a fork ({repo}): Cleave does not push there. Nothing was done.":
        "Гілка PR у форку ({repo}): Cleave туди не пушить. Нічого не зроблено.",
    "Cleave does not push to the branch {branch}. Nothing was done.":
        "Cleave не пушить у гілку {branch}. Нічого не зроблено.",
    "The push to {ref} ran, but {forge} does not show {sha} as the head. Check the PR's commits before pushing"
    " again: {url}":
        "Пуш у {ref} виконано, але {forge} не показує {sha} як останній коміт. Перевірте коміти PR, перш ніж"
        " пушити знову: {url}",
    "Not pushed to {ref}: {why}.": "Не запушено в {ref}: {why}.",
    "Pushed {sha} to {ref}: {url}": "Запушено {sha} у {ref}: {url}",
    "pushed {sha}": "запушено {sha}",
    'Reply "post replies {numbers}" to answer the fixed threads.':
        'Відповідайте "post replies {numbers}", щоб відповісти у виправлених тредах.',

    # grammar.py: check_command's answers and describe()
    'This is a review message: "post replies" works on a re-check message. Nothing was done.':
        'Це повідомлення рев\'ю: "post replies" працює в повідомленні повторної перевірки. Нічого не зроблено.',
    'This is a re-check message: reply "post replies 1 3". Nothing was done.':
        'Це повідомлення повторної перевірки: відповідайте "post replies 1 3". Нічого не зроблено.',
    'This is a threads message: reply "push", "post all", "text 2", "diff" or "again: …". Nothing was done.':
        'Це повідомлення про треди: відповідайте "push", "post all", "text 2", "diff" або "again: …".'
        ' Нічого не зроблено.',
    '"{action}" works on a fix message of your own PR (threads or self-review findings). Nothing was done.':
        '"{action}" працює в повідомленні про виправлення вашого PR (треди чи зауваження самоперевірки).'
        ' Нічого не зроблено.',
    'This is a findings message: reply "push", "diff" or "again: …". Nothing was done.':
        'Це повідомлення про зауваження: відповідайте "push", "diff" або "again: …". Нічого не зроблено.',
    '"fix" works on the message of a self-review of your own PR. Nothing was done.':
        '"fix" працює в повідомленні самоперевірки вашого PR. Нічого не зроблено.',
    'Edit one number at a time: "edit 2: …". Nothing was done.':
        'Редагуйте по одному номеру: "edit 2: …". Нічого не зроблено.',
    'Name a number: "text 2". Nothing was done.': 'Вкажіть номер: "text 2". Нічого не зроблено.',
    'Draft one number at a time: "draft 7". Nothing was done.':
        'Чернетки — по одному номеру: "draft 7". Нічого не зроблено.',
    "Nothing left to post: every drafted reply is already posted at this head. Nothing was done.":
        "Публікувати нічого: усі чернетки відповідей уже опубліковано на цьому коміті. Нічого не зроблено.",
    'Name the replies: "post replies 1 3". Nothing was done.':
        'Вкажіть відповіді: "post replies 1 3". Нічого не зроблено.',
    "Nothing left to post: every confirmed finding is already posted at this head. Nothing was done.":
        "Публікувати нічого: усі підтверджені зауваження вже опубліковано на цьому коміті. Нічого не зроблено.",
    "Nothing left to post: every confirmed finding and question is already posted at this head. Nothing was done.":
        "Публікувати нічого: усі підтверджені зауваження й питання вже опубліковано на цьому коміті."
        " Нічого не зроблено.",
    "Unknown number: {numbers}. Nothing was done.": "Невідомий номер: {numbers}. Нічого не зроблено.",
    "Unknown numbers: {numbers}. Nothing was done.": "Невідомі номери: {numbers}. Нічого не зроблено.",
    '#{n} was dropped: reply "draft {n}" first. Nothing was done.':
        '#{n} відкинуто: спершу відповідайте "draft {n}". Нічого не зроблено.',
    "#{n} is already posted at this head. Nothing was done.":
        "#{n} уже опубліковано на цьому коміті. Нічого не зроблено.",
    "#{n} is not a dropped number. Nothing was done.": "#{n} немає серед відкинутих. Нічого не зроблено.",
    '#{n} is drafted already: reply "text {n}". Nothing was done.':
        '#{n} уже має чернетку: відповідайте "text {n}". Нічого не зроблено.',
    "Nothing to post: name numbers or keep the Summary. Nothing was done.":
        "Публікувати нічого: вкажіть номери або залиште Summary. Нічого не зроблено.",
    "post {numbers} + {event} at {head}": "post {numbers} + {event} на {head}",
    ", no summary": ", без Summary",
    "{event} without a body at {head}": "{event} без тексту на {head}",
    "{event} with the Summary at {head}": "{event} із Summary на {head}",
    ", anyway": ", попри все (anyway)",
    "skip this head": "skip (пропустити цей коміт)",

    # replies.py: answers to replies and taps ("Reviewer mode is off on this daemon…" is in commands.py)
    "This repo is no longer reviewed; nothing was done.":
        "Рев'ю цього репозиторію більше не ведеться; нічого не зроблено.",
    "This line takes no replies; nothing was done.": "Цей рядок не приймає відповідей; нічого не зроблено.",
    'Only "review again" and "skip" work on this line; nothing was done.':
        'На цей рядок діють лише "review again" і "skip"; нічого не зроблено.',
    "claude is not logged in on the host: only exact replies work now; nothing was done.":
        "claude на хості не залогінений: зараз працюють лише точні команди; нічого не зроблено.",
    "claude is not logged in on the host: nothing was started.":
        "claude на хості не залогінений: нічого не запущено.",
    "The forge token is failing (see the dashboard): nothing posted.":
        "Токен {forge} не працює (див. дашборд): нічого не опубліковано.",
    "Already handled.": "Уже оброблено.",
    "Cancelled: nothing was done.": "Скасовано: нічого не зроблено.",
    "Expired: reply again; nothing was done.": "Час вийшов: відповідайте ще раз; нічого не зроблено.",
    "Understood: {command}. Correct?": "Я зрозумів так: {command}. Правильно?",
    "Yes": "Так",
    "No": "Ні",
    "Editing {n}: the new text comes in a few minutes; nothing is posted.":
        "Редагую {n}: новий текст буде за кілька хвилин; нічого не публікується.",
    "Drafting {n}: the comment comes in a few minutes; nothing is posted.":
        "Готую чернетку {n}: коментар буде за кілька хвилин; нічого не публікується.",
    "Checking before posting: {command}.": "Перевіряю перед публікацією: {command}.",
    "A review of {ref} at this head is already queued.": "Рев'ю {ref} на цьому коміті вже в черзі.",
    "{ref} is not on the board any more; nothing was done.": "{ref} уже немає на дошці; нічого не зроблено.",
    "Queued a review of {ref} at {head}.": "Рев'ю {ref} на {head} поставлено в чергу.",
    "Checking before pushing.": "Перевіряю перед пушем.",
    "Push the fix with protected files ({paths}) to {ref}, then post every drafted reply?":
        "Запушити виправлення із захищеними файлами ({paths}) у {ref}, а тоді опублікувати всі чернетки відповідей?",
    "Push the fix with protected files ({paths}) to {ref}?":
        "Запушити виправлення із захищеними файлами ({paths}) у {ref}?",
    "Push the fix that failed lint to {ref}, then post every drafted reply?":
        "Запушити виправлення, що не пройшло лінт, у {ref}, а тоді опублікувати всі чернетки відповідей?",
    "Push the fix that failed lint to {ref}?": "Запушити виправлення, що не пройшло лінт, у {ref}?",
    "Checking before pushing; once the push lands, every drafted reply is posted.":
        "Перевіряю перед пушем; щойно пуш пройде, опублікую всі чернетки відповідей.",
    "This job changed no code: there is no patch.": "Ця задача не змінила коду: патча немає.",
    "Patch cut: the dashboard shows all of it.": "Патч обрізано: на дашборді він повністю.",
    "A run on {ref} is already queued.": "Запуск для {ref} уже в черзі.",
    "A push or a post of a fix of {ref} is under way; try again when it ends. Nothing was done.":
        "Пуш або публікація виправлення {ref} ще триває; спробуйте, коли закінчиться. Нічого не зроблено.",
    "This is not the newest self-review of {ref} at its head. Nothing was done.":
        "Це не найновіша самоперевірка {ref} на його поточному коміті. Нічого не зроблено.",
    "Cannot fix the findings of {ref}: {why}. Nothing was done.":
        "Не можу виправити зауваження {ref}: {why}. Нічого не зроблено.",
    'Fixing the findings of {ref} at {head}: the result comes here; nothing is pushed until you reply "push".':
        'Виправляю зауваження {ref} на {head}: результат прийде сюди; нічого не буде запушено, доки ви не'
        ' відповісте "push".',
    "{ref} has no threads waiting on you any more; nothing was done.":
        "У {ref} більше немає тредів, що чекають на вас; нічого не зроблено.",
    "Queued a new run on {ref} at {head}.": "Новий запуск для {ref} на {head} поставлено в чергу.",
    "Skipped {ref} at {head}: no automatic review of this head.":
        "Пропущено {ref} на {head}: автоматичного рев'ю цього коміту не буде.",
    "Internal error ({name}); nothing was done.": "Внутрішня помилка ({name}); нічого не зроблено.",
    "This reply is from {at}; send it again to act on it. Nothing was done.":
        "Ця відповідь від {at}; надішліть її ще раз, щоб її виконати. Нічого не зроблено.",
    # replies.py: what a command run from the dashboard did (announce_dashboard, OUTCOME)
    "🖥 Dashboard: {command} — {outcome}": "🖥 Дашборд: {command} — {outcome}",
    "done": "виконано",
    "partly done": "виконано частково",
    "failed": "не вдалося",
    "not verified": "не перевірено",
    "nothing to do": "нема чого робити",
    "queued": "поставлено в чергу",
    "refused": "відмовлено",
    "interrupted: the daemon is shutting down": "перервано: демон зупиняється",
    "reply in thread {thread}, then resolve it": "відповідь у треді {thread}, потім тред закрити",
    "reply in thread {thread}, left unresolved": "відповідь у треді {thread}, тред лишається відкритим",
    "answer to review {review}": "відповідь на рев'ю {review}",
    "names no single thread or review: it cannot be posted": "не вказує на один тред чи рев'ю: опублікувати не можна",

    # report_edit.py: an item's note
    "moves to {line}": "зміщується на {line}",
    "outside the diff": "поза diff",

    # Reasons stored in English and shown in lines (runner.py, small_jobs.py, posting.py)
    "PR gone": "PR більше немає",
    "turn gone": "черга вже не ваша",
    "interrupted (daemon restarted)": "перервано (демон перезапустився)",
    "the session failed": "сесія завершилася помилкою",
    "no report written": "звіт не записано",
    "no replies plan written": "план відповідей не записано",
    "the session changed its job clone's git config": "сесія змінила git config клону своєї задачі",
    "draft unreadable": "чернетку не вдалося прочитати",
    "the review is outdated": "рев'ю застаріло",
    "usage limit reached": "вичерпано ліміт використання",
    "claude login failing": "вхід claude не працює",
    "the job's report file is missing": "файлу звіту задачі немає",
    "the session wrote no new text": "сесія не написала нового тексту",
    "Prepare's threads snapshot in this job's copy is unreadable":
        "знімок тредів від Prepare у копії цієї задачі не читається",
    "the job copy's posting directory is not Cleave's": "тека публікації в копії задачі не належить Cleave",
    "the self-review's report is gone": "звіту самоперевірки вже немає",
    "no confirmed findings": "підтверджених зауважень немає",
    "no verdicts written": "вердикти не записано",
    # runner.py: why a fix's lint failed or did not run (run.fix["lint"]); those with a field are the model's
    "the lint found problems": "лінт знайшов проблеми",
    "the lint found problems in the fix's files": "лінт знайшов проблеми у файлах виправлення",
    "the lint run hit compile errors": "запуск лінту натрапив на помилки компіляції",
    "the fix touches protected files": "виправлення зачіпає захищені файли",
    "the PR's base is not a plain branch name": "база PR — не проста назва гілки",
    "the build slot stayed busy": "слот збірки так і лишився зайнятим",
    "the lint timed out": "лінт не вклався в час",

    # service.py: why the findings of a self-review cannot be fixed (Fix findings…, "fix")
    "no address_doc": "немає address_doc",
    "not your PR": "це не ваш PR",
    "no finished self-review at this head": "немає завершеної самоперевірки цього коміту",

    # service.py: the state line of the message of a PR that left the board
    "the PR is no longer on the board": "PR більше немає на дошці",
}

NOUNS: dict[str, tuple[str, str, str]] = {
    "file": ("файл", "файли", "файлів"),
    "candidate": ("кандидат", "кандидати", "кандидатів"),
    "question": ("питання", "питання", "питань"),
    "comment": ("коментар", "коментарі", "коментарів"),
    "drafted reply": ("чернетка відповіді", "чернетки відповідей", "чернеток відповідей"),
    "more line": ("рядок", "рядки", "рядків"),
    "review": ("рев'ю", "рев'ю", "рев'ю"),
    "note": ("коментар", "коментарі", "коментарів"),
    "finding": ("зауваження", "зауваження", "зауважень"),
}
