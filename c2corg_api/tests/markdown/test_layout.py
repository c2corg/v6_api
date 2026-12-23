from c2corg_api.markdown import parse_code


def test_blocks_over_several_blocks_of_the_parser():
    # each block spans blank lines: read up to its closing marker only
    text = '\n\n'.join(
        f'[cards]\n[Card {i}](https://example.org/{i})\n\ntext {i}\n[/cards]'
        for i in range(300)
    )
    html = parse_code(text)
    assert html.count('c2c:role="cards"') == 300
    assert html.index('Card 0') < html.index('text 0') < html.index('Card 1')
    assert '[/cards]' not in html


def test_text_after_an_unclosed_block():
    html = parse_code('[tabs]\n[tab=A]\none\n\n[tab=B]\n\ntwo')
    assert html.count('c2c:role="tab"') == 2
    assert 'two' in html
