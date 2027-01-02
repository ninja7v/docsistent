"""What the lines in SVG drawings connect. The examples are shortened from files that the programs made."""

import base64
import json
import subprocess
import sys
import time
import urllib.parse
import zlib
from html import escape

import pytest

from docsistent import linked
from docsistent.formats.isolated import WORKER, convert

ARROW = '<defs><marker id="arrow"><path d="M0 0L10 5L0 10z"/></marker></defs>'


def read(inner, attributes=""):
    answer = convert("svg", f'<svg xmlns="http://www.w3.org/2000/svg" {attributes}>{inner}</svg>'.encode())
    return answer["statements"], answer["unclear"]


def boxed(name, x, y=0):
    return f'<rect x="{x}" y="{y}" width="100" height="50" fill="#fff"/><text x="{x + 20}" y="{y + 30}">{name}</text>'


def test_graphviz():
    def node(name, said):
        return f'<g class="node"><title>{name}</title><text>{said}</text></g>'

    def edge(title, *heads, said=""):
        points = {"end": "100,0 96,2 96,-2 100,0", "start": "0,0 4,2 4,-2 0,0"}
        shapes = "".join(f'<polygon points="{points[x]}"/>' for x in heads)
        return f'<g class="edge"><title>{title}</title><path d="M4,0C40,0 60,0 96,0"/>{shapes}<text>{said}</text></g>'

    said, unclear = read(
        node("a", "Web server")
        + node("b", "Cache")
        + node("users", "users id [INTEGER] " + "name [TEXT] " * 9)
        + edge("a&#45;&gt;b", "end", said="asks")
        + edge("a:p1&#45;&gt;b:p2", "start")
        + edge("b&#45;&#45;users")
        + edge("a&#45;&gt;a", "end")
        + edge("a&#45;&gt;gone", "end")
    )
    assert sorted(said) == [
        'A line connects "Cache" and "users".',
        'An arrow goes from "Cache" to "Web server".',
        'An arrow goes from "Web server" back to itself.',
        'An arrow with the text "asks" goes from "Web server" to "Cache".',
    ]
    assert unclear == 1


def test_mermaid():
    def node(name, said):
        return f'<g class="node" id="flowchart-{name}-7"><foreignObject><p>{said}</p></foreignObject></g>'

    new = '<path class="flowchart-link" id="x-L_my_app_db_0" data-id="L_my_app_db_0" marker-end="url(#x_pointEnd)"/>'
    new += '<g class="edgeLabel"><g data-id="L_my_app_db_0"><foreignObject>wri<b>tes</b></foreignObject></g></g>'
    old = '<path class="flowchart-link LS-db LE-log" id="L-db-log-0" style="fill:none;"/>'
    said, unclear = read(node("my_app", "App<br>server") + node("db", "Database") + node("log", "Log") + new + old)
    assert said == [
        'An arrow with the text "writes" goes from "App server" to "Database".',
        'A line connects "Database" and "Log".',
    ]
    assert not unclear
    unsure = '<path class="flowchart-link" id="L_a_b_c_0" marker-end="url(#pointEnd)"/>'  # a and b_c, or a_b and c
    assert read("".join(node(x, x.upper()) for x in ("a", "b_c", "a_b", "c")) + unsure) == ([], 1)


def test_mermaid_sequence():
    actors = '<text class="actor" x="100">Client</text><text class="actor" x="300">Server</text>'
    message = '<text class="messageText">{}</text><line class="messageLine0" x1="{}" x2="{}" {}/>'
    ends = 'marker-start="url(#sequencenumber)" marker-end="url(#arrowhead)"'
    said, unclear = read(
        actors + message.format("Hello", 101, 296, ends) + message.format("Done", 299, 104, ends) + actors
    )
    assert said == [
        'An arrow with the text "Hello" goes from "Client" to "Server".',
        'An arrow with the text "Done" goes from "Server" to "Client".',
    ]
    assert not unclear and read(actors + message.format("?", 101, 200, ends)) == ([], 1)


def test_plantuml():
    def entity(number, name, more=""):
        return f'<g class="entity" id="{number}" data-qualified-name="p.{name}"><text>{name}</text>{more}</g>'

    link = '<g class="link" data-entity-1="e1" data-entity-2="e2" data-link-type="{}">{}<path d="M0,0 L100,0"/></g>'
    head = '<polygon points="0,0,5,2,5,-2,0,0"/>'
    nodes = entity("e1", "Order", "<text>total : int</text>") + entity("e2", "Customer")
    assert read(nodes + link.format("dependency", head)) == (['An arrow goes from "Customer" to "Order".'], 0)
    assert read(nodes + link.format("composition", head)) == (['A line connects "Order" and "Customer".'], 0)


def drawio(cells, packed=False):
    model = f"<mxGraphModel><root>{cells}</root></mxGraphModel>"
    if packed:
        pack = zlib.compressobj(wbits=-15)
        model = base64.b64encode(pack.compress(urllib.parse.quote(model).encode()) + pack.flush()).decode()
    return f'content="{escape(f"<mxfile><diagram>{model}</diagram></mxfile>")}"'


def cell(number, value="", x=0, y=0, parent="1"):
    place = f'<mxGeometry x="{x}" y="{y}" width="100" height="50" as="geometry"/>'
    return f'<mxCell id="{number}" value="{escape(value)}" vertex="1" parent="{parent}">{place}</mxCell>'


@pytest.mark.parametrize("packed", [False, True])
def test_drawio(packed):
    cells = '<mxCell id="0"/><mxCell id="1" parent="0"/><mxCell id="off" parent="0" visible="0"/>'
    cells += cell("a", "<b>Web</b><br>server") + cell("b", "Cache", 300) + cell("c", "Old", 600, parent="off")
    cells += '<mxCell id="l" edge="1" parent="1" source="a" target="b"/>'
    cells += '<mxCell id="t" value="reads" vertex="1" connectable="0" parent="l"/>'
    cells += '<mxCell id="m" edge="1" parent="1" style="startArrow=classic;endArrow=none" source="a" target="b"/>'
    cells += '<mxCell id="n" edge="1" parent="off" source="a" target="c"/>'
    # Not attached: one end touches the cache, and the other nothing.
    loose = '<mxCell edge="1" parent="1" source="a"><mxGeometry as="geometry"><mxPoint x="{}" y="25" as="targetPoint"/>'
    cells += f"{loose.format(300)}</mxGeometry></mxCell>{loose.format(200)}</mxGeometry></mxCell>"
    said, unclear = read("", drawio(cells, packed))
    assert said == [
        'An arrow with the text "reads" goes from "Web server" to "Cache".',
        'An arrow goes from "Cache" to "Web server".',
        'An arrow goes from "Web server" to "Cache".',
    ]
    assert unclear == 1


def test_excalidraw():
    def part(number, kind, **more):
        return {"id": number, "type": kind, "x": 0, "y": 0, "width": 50, "height": 50} | more

    scene = {
        "elements": [
            part("a", "rectangle"),
            part("t", "text", text="Agent", containerId="a"),
            part("b", "text", text="Gateway", x=300),
            part("w", "text", text="OTLP", containerId="l"),
            part(
                "l",
                "arrow",
                points=[[50, 0], [300, 0]],
                startBinding={"elementId": "a"},
                endBinding={"elementId": "b"},
                startArrowhead=None,
                endArrowhead="arrow",
            ),
            part("gone", "arrow", isDeleted=True),
        ]
    }
    packed = {"encoding": "bstring", "compressed": True, "encoded": zlib.compress(json.dumps(scene).encode())}
    packed["encoded"] = packed["encoded"].decode("latin-1")
    data = base64.b64encode(json.dumps(packed, ensure_ascii=False).encode("latin-1")).decode()
    inner = f"<!-- payload-start -->{data}<!-- payload-end --><text>Agent</text>"
    assert read(inner) == (['An arrow with the text "OTLP" goes from "Agent" to "Gateway".'], 0)


def test_places_tell_what_other_drawings_connect():
    line = '<g stroke="#000" marker-end="url(#arrow)"><line x1="100" y1="25" x2="198" y2="25"/></g>'
    wanted = ['An arrow goes from "Web" to "Cache".']
    assert read(ARROW + boxed("Web", 0) + boxed("Cache", 200) + line) == (wanted, 0)
    # The arrowhead as a shape of its own, in a group that is moved and scaled, and a path with curves.
    path = '<path fill="none" stroke="#000" d="M50 12.5h20c5 0 5 0 10 0L96 12.5"/>'
    path += '<path fill="#000" d="M100 12.5l-5-2v4z"/>'
    small = boxed("Web", 0) + boxed("Cache", 200)
    assert read(f'<g transform="translate(9 9) scale(2)">{small.replace("200", "100")}{path}</g>')[1] >= 0
    assert read(f'<g transform="scale(.5)">{small}</g>{path}') == (wanted, 0)


def test_symbols_of_database_relations_are_not_arrowheads():
    line = '<line stroke="#000" x1="100" y1="25" x2="200" y2="25" marker-{}="url(#x_er-{})"/>'
    boxes = boxed("Customer", 0) + boxed("Order", 200)
    for name in ("onlyOneEnd", "zeroOrOneEnd", "oneOrMoreEnd", "zeroOrMoreEnd"):
        assert read(boxes + line.format("end", name)) == (['A line connects "Customer" and "Order".'], 0)


def test_a_coloured_label_is_not_an_arrowhead():
    nodes = "".join(f'<g class="node"><title>{x}</title><text>Box {x}</text></g>' for x in "ab")
    label = '<polygon fill="red" points="40,20 60,20 60,40 40,40 40,20"/><text>hi</text>'
    edge = f'<g class="edge"><title>a--b</title><path d="M0,0C10,0 90,0 100,0"/>{label}</g>'
    assert read(nodes + edge) == (['A line with the text "hi" connects "Box a" and "Box b".'], 0)


def test_a_text_in_two_forms_is_where_its_second_form_is():
    for place in ('transform="translate(50 30)"', 'x="50" y="30" style="text-anchor:middle"'):
        web = f"<switch><foreignObject><p>Web</p></foreignObject><text {place}>Web</text></switch>"
        line = '<line stroke="#000" x1="100" y1="25" x2="200" y2="25"/>'
        boxes = boxed("Web", 0).split("<text")[0] + web + boxed("Cache", 200)
        assert read(boxes + line) == (['A line connects "Web" and "Cache".'], 0)


def test_odd_files_do_not_take_minutes():
    start = time.monotonic()
    assert read(f"<!-- payload-start -->A{' ' * 300_000}")[0] == []
    linked._labels(b"<svg><text>a</text><text>b</text></svg>" + b"<?xml " * 100_000)
    assert time.monotonic() - start < 20


def test_what_is_not_clear_is_only_counted():
    line = '<line stroke="#000" x1="100" y1="25" x2="{}" y2="25" marker-end="url(#arrow)"/>'
    boxes = ARROW + boxed("Web", 0) + boxed("Cache", 200)
    assert read(boxes + line.format(150)) == ([], 1)
    assert read(boxes + '<line stroke="#000" x1="0" y1="90" x2="300" y2="90"/>') == ([], 0)  # a rule
    hidden = line.format(198).replace("<line", '<line style="display:none"')
    assert read(boxes + hidden) == ([], 0)


@pytest.mark.parametrize(
    "body",
    [
        "",
        "<path d='M'/><path d='L 1'/><path d='M 1 1 A 1'/><polygon points='1'/><rect width='x'/>",
        "<g transform='skewX(3)'><text>a</text><text>b</text></g>",
        "<g class='edge'/><g class='node'/><path class='flowchart-link'/><g class='link'/>",
        "<line class='messageLine0'/><text class='actor'>a</text>",
        "<!-- payload-start -->AAAA<!-- payload-end -->",
        "<g>" * 3000,
    ],
)
def test_damaged_drawings_say_nothing(body):
    assert read(body)[0] == []
    assert read(body, 'content="<mxfile><diagram>AAAA</diagram></mxfile>"')[0] == []


def test_a_small_file_cannot_unpack_to_gigabytes():
    pack = zlib.compressobj(9, wbits=-15)
    data = b"".join(pack.compress(b" " * 1_000_000) for _ in range(30)) + pack.flush()
    assert read("", f'content="&lt;mxfile&gt;&lt;diagram&gt;{base64.b64encode(data).decode()}"') == ([], 0)


def test_connections_are_statements_of_the_picture():
    line = '<line stroke="#000" x1="100" y1="25" x2="{}" y2="25" marker-end="url(#arrow)"/>'
    boxes = f"<svg>{ARROW}{boxed('Web', 0)}{boxed('Cache', 200)}"
    texts = 'It has the texts "Web", "Cache".'
    arrow = 'An arrow goes from "Web" to "Cache".'
    found = [
        {"data": f"{boxes}{lines}</svg>".encode(), "statements": [texts], "why_not": "only the texts"}
        for lines in (line.format(198), line.format(198) + line.format(150).replace("25", "40"), "")
    ]
    linked._add_connections(found)
    assert [x["statements"] for x in found] == [[texts, arrow], [texts, arrow], [texts]]
    assert found[0]["why_not"] == "" and "one of its lines" in found[1]["why_not"]
    assert found[2]["why_not"] == "only the texts"


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="macOS has no such limit")
def test_a_file_cannot_take_all_memory():
    code = (
        "import runpy, sys; m = runpy.run_path('__main__.py'); m['limit_memory'].__globals__['MOST_MEMORY'] = 1 << 29\n"
    )
    code += "m['limit_memory']()\ntry: bytearray(1 << 30)\nexcept MemoryError: print('refused')"
    run = subprocess.run([sys.executable, "-c", code], cwd=WORKER, capture_output=True, text=True)
    assert run.stdout.strip() == "refused", run.stderr


def test_round_and_turned_shapes():
    line = '<line stroke="#000" x1="100" y1="25" x2="198" y2="25" marker-end="url(#arrow)"/>'
    arrow = (['An arrow goes from "Web" to "Cache".'], 0)
    for second in (
        '<circle cx="230" cy="25" r="30" fill="#fff"/>',
        '<ellipse cx="250" cy="25" rx="50" ry="25" fill="#fff"/>',
        '<rect transform="rotate(90 250 25)" x="225" y="-25" width="50" height="100" fill="#fff"/>',
        '<rect transform="matrix(1 0 0 1 200 0)" x="0" y="0" width="100" height="50" fill="#fff"/>',
        '<rect transform="rotate(360)" x="200" y="0" width="100" height="50" fill="#fff"/>',
    ):
        assert read(ARROW + boxed("Web", 0) + second + '<text x="220" y="30">Cache</text>' + line) == arrow, second


def test_an_arrow_in_both_directions():
    ends = 'marker-start="url(#arrow)" marker-end="url(#arrow)"'
    line = f'<line stroke="#000" x1="102" y1="25" x2="198" y2="25" {ends}/>'
    said, _ = read(ARROW + boxed("Web", 0) + boxed("Cache", 200) + line)
    assert said == ['An arrow in both directions connects "Web" and "Cache".']


def test_a_map_is_no_diagram():
    boxes = "".join(boxed(f"n{n}", 200 * n) for n in range(600))
    assert read(boxes + '<line stroke="#000" x1="100" y1="25" x2="200" y2="25"/>')[0] == []
