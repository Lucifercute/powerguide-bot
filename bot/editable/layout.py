"""Rendered-layout findings per slide, phrased as instructions for the model."""
import json

# Smallest readable size on a 1600 px wide slide (scaled for other canvases).
MIN_FONT_PX = 20
# Details (the lower floor of a presentation for reading, block data-tier="2"): 10 pt in PowerPoint.
MIN_DETAIL_FONT_PX = 17
EXEMPT = {'cover', 'closing'}
SCHEMES = {'process', 'timeline', 'network'}
SCHEME_COVERAGE = .4  # a row of steps is limited by the width: the code puts it in the middle (export-pptx.js)
PHOTO_GAP = 'photo_at_title'


def layout_issues(rows):
    """Content that is small inside the free area below the title, or sits in its top part."""
    issues = []
    for row in rows:
        if not row or row.get('visualType') in EXEMPT or not row.get('region') or not row.get('content'):
            continue
        region, content = row['region'], row['content']
        if region['h'] <= 0:
            continue
        if 'photoGap' in row:
            issues.append({'slide': row['slide'], 'reason': PHOTO_GAP, 'title_bottom': row['titleBottom'],
                           'hint': f'Фото стоит вплотную к заголовку: между ними {row["photoGap"]} px. '
                                   'Опусти фото и блоки рядом с ним, чтобы под заголовком было не меньше 24 px; '
                                   'если снизу мало места — уменьши их, пропорции фото сохрани. '
                                   'Заголовок не меняй: та же ширина, те же место, кегль и переносы строк.'})
        coverage = content['h'] / region['h']
        if row.get('visualType') in SCHEMES:
            if coverage < SCHEME_COVERAGE:
                issues.append({'slide': row['slide'], 'reason': 'small_scheme', 'height_coverage': round(coverage, 3),
                               'hint': f'Схема мелкая: занимает {coverage:.0%} высоты под заголовком. Увеличь сами фигуры узлов, '
                                       'иконки и кегль подписей, насколько позволяет ширина узла; слова не разрывай. '
                                       'Пустые контейнеры не растягивай, новый текст не добавляй.'})
            continue
        lower = (region['y'] + region['h'] - content['y'] - content['h']) / region['h']
        upper = (content['y'] - region['y']) / region['h']
        if coverage < .55:
            issues.append({'slide': row['slide'], 'reason': 'undersized_content', 'height_coverage': round(coverage, 3),
                           'hint': f'Содержимое занимает {coverage:.0%} высоты свободной зоны под заголовком. '
                                   'Увеличь сами элементы — узлы, диаграмму, числа, иконки, кегль основного текста — '
                                   'чтобы они занимали не меньше 60–70 % высоты зоны. Растягивание пустых контейнеров '
                                   'и добавление новых фактов не решают задачу.'})
        elif lower > .25 and lower - upper > .15:
            issues.append({'slide': row['slide'], 'reason': 'top_heavy', 'lower_gap': round(lower, 3),
                           'hint': f'Нижние {lower:.0%} свободной зоны пусты: содержимое прижато вверх. '
                                   'Распредели его по высоте зоны или увеличь масштаб главного элемента.'})
    return issues


def slide_issues(result) -> dict:
    """{slide: [hints]} from all rendered checks."""
    found = {}

    def add(slide, hint):
        found.setdefault(int(slide), []).append(hint)
    for row in result.get('textBounds', []):
        if row['issues']:
            add(row['slide'], 'Текст выходит за край слайда: ' + json.dumps(row['issues'][:5], ensure_ascii=False)
                + '. Сократи отступы и размер графики, не уменьшая кегль ниже минимума.')
    for row in result.get('edgeText', []):
        if row['items']:
            add(row['slide'], 'Текст прижат к краю слайда без поля: ' + json.dumps(row['items'][:4], ensure_ascii=False)
                + '. Держи весь текст в зоне контента паспорта; поля слайда — padding у &, а не позиционирование.')
    for row in result.get('smallText', []):
        if row['items']:
            add(row['slide'], f'Кегль ниже минимума ({MIN_FONT_PX} px; у деталей data-tier="2" — {MIN_DETAIL_FONT_PX} px): '
                + json.dumps(row['items'][:6], ensure_ascii=False) + '. Подними кегль, при нехватке места — '
                'перестрой композицию или сократи отступы.')
    for row in result.get('brokenWords', []):
        if row['items']:
            add(row['slide'], 'Слово разорвано переносом посередине: ' + json.dumps(row['items'][:3], ensure_ascii=False)
                + '. Блоку не хватает ширины: расширь колонку или уменьши кегль в пределах паспорта.')
    for row in result.get('wordFit', []):
        if row.get('failed'):
            add(row['slide'], 'Слово не помещается в свой блок даже при уменьшенном кегле: '
                + json.dumps([w for w, *_ in row['failed'][:3]], ensure_ascii=False)
                + '. Расширь блок или колонку под самое длинное слово; кегль — в пределах паспорта.')
    for row in result.get('collisions', []):
        if row.get('text'):
            add(row['slide'], 'Тексты наезжают друг на друга: ' + json.dumps(row['text'][:4], ensure_ascii=False)
                + '. Разведи элементы: у каждой подписи своё место, не пересекающее другие подписи и плашки.')
        if row.get('panels'):
            add(row['slide'], 'Плашки с текстом перекрываются: ' + json.dumps(row['panels'][:4], ensure_ascii=False)
                + '. Задай им промежуток (gap) и общую сетку вместо ручных координат.')
        if row.get('dangling'):
            add(row['slide'], f'Соединительные линии обрываются в пустоте, свободные концы (x, y): {row["dangling"][:4]}. '
                'Каждая линия должна идти от узла к узлу; координаты линий бери из той же сетки, что и узлы, '
                'в одной системе координат (SVG viewBox = размеру схемы).')
        if row.get('spill'):
            add(row['slide'], 'Текст выходит за край своей плашки или упирается в него без отступа (текст, на сколько px за край): '
                + json.dumps(row['spill'][:4], ensure_ascii=False)
                + '. Дай плашке высоту по содержимому или больше места; кегль не ниже минимума, текст не сокращай.')
    for row in result.get('busyBackground', []):
        if row.get('items'):
            kinds = {'panel': 'плашка', 'text': 'текст'}
            items = [[kinds.get(kind, kind), text, '; '.join(f'x {a}–{b} %, y {c}–{d} %' for a, b, c, d in where) or 'край декора']
                     for kind, text, where in row['items'][:4]]
            add(row['slide'], 'Текст или плашка лежит на занятом месте фона — логотипе, колонтитуле, декоре '
                '(что, начало текста, занятое место): ' + json.dumps(items, ensure_ascii=False)
                + '. Сдвинь или сузь эти блоки, чтобы они обходили занятые места; зоны — по паспорту, кегль не уменьшай.')
    for row in result.get('userPhotos', []):
        for photo in row.get('items') or []:
            if photo.get('badFrame'):
                add(row['slide'], f'Рамка фото пользователя не в его пропорциях: фото {photo["own"]:.2f}:1, '
                    f'рамка {photo["frame"]:.2f}:1. Задай <img> width и height в px так, чтобы height = width / '
                    f'{photo["own"]:.3f}, и перестрой соседние блоки под эту рамку; фото не растягивать.')
            if photo.get('small'):
                add(row['slide'], f'Фото пользователя занимает {photo["area"]:.0%} площади слайда, нужно не меньше 35 %. '
                    'Увеличь рамку фото (в тех же пропорциях), текстовую колонку сделай уже; фото может доходить до краёв слайда.')
            if photo.get('covered'):
                add(row['slide'], 'Текст лежит на фото пользователя: ' + json.dumps(photo['covered'], ensure_ascii=False)
                    + '. Убери текст и плашки с фото: у фото своё место, у текста своё.')
    for issue in result.get('layoutIssues', []):
        add(issue['slide'], issue['hint'])
    for issue in result.get('compositionIssues', []):
        for slide in issue['slides']:
            add(slide, issue['hint'])
    return found
