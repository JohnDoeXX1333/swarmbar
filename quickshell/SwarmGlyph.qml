import QtQuick
import QtQuick.Shapes

// Resolution-independent stroke icons for Swarmbar.
// Every mark is a vector path on a 24 unit grid, so nothing depends on an
// installed font having the glyph (the command key mark was tofu before).
Item {
    id: glyph

    property string name: "agent"
    property color color: Swarm.text
    property real size: 14
    property real stroke: 1.5

    implicitWidth: size
    implicitHeight: size
    width: size
    height: size

    readonly property var paths: ({
        // Looped square, the Mac command key
        "command": "M 18 3 a 3 3 0 0 0 -3 3 v 12 a 3 3 0 0 0 3 3 a 3 3 0 0 0 3 -3 a 3 3 0 0 0 -3 -3 H 6 a 3 3 0 0 0 -3 3 a 3 3 0 0 0 3 3 a 3 3 0 0 0 3 -3 V 6 a 3 3 0 0 0 -3 -3 a 3 3 0 0 0 -3 3 a 3 3 0 0 0 3 3 h 12 a 3 3 0 0 0 3 -3 a 3 3 0 0 0 -3 -3 z",
        // Eight ray spark
        "spark": "M 12 3 V 21 M 3 12 H 21 M 5.8 5.8 L 18.2 18.2 M 18.2 5.8 L 5.8 18.2",
        // Shell prompt
        "prompt": "M 5 7 L 11 12 L 5 17 M 13 18 H 20",
        // Lowercase pi
        "pi": "M 4 8 H 20 M 9 8 V 19 M 15 8 V 16 a 3 3 0 0 0 3 3 h 1",
        // Lifting arch
        "arch": "M 4 20 C 6 10 9 4 12 4 C 15 4 18 10 20 20 M 8.5 14 H 15.5",
        // Tiled panes
        "panes": "M 6 4 H 18 a 2 2 0 0 1 2 2 V 18 a 2 2 0 0 1 -2 2 H 6 a 2 2 0 0 1 -2 -2 V 6 a 2 2 0 0 1 2 -2 z M 12 4 V 20 M 12 12 H 20",
        // Generic agent: ring with a core
        "agent": "M 4 12 a 8 8 0 1 0 16 0 a 8 8 0 1 0 -16 0 M 10 12 a 2 2 0 1 0 4 0 a 2 2 0 1 0 -4 0",
        "search": "M 4 10.5 a 6.5 6.5 0 1 0 13 0 a 6.5 6.5 0 1 0 -13 0 M 20 20 L 15.2 15.2",
        "return": "M 19 5 V 11 a 4 4 0 0 1 -4 4 H 5 M 9 11 L 5 15 L 9 19",
        "check": "M 5 12.5 L 10 17.5 L 19.5 7",
        "close": "M 6.5 6.5 L 17.5 17.5 M 17.5 6.5 L 6.5 17.5",
        "jump": "M 7 17 L 17 7 M 9 7 H 17 V 15",
        "updown": "M 8 9 L 12 5 L 16 9 M 8 15 L 12 19 L 16 15",
        "note": "M 7 4 H 17 a 2 2 0 0 1 2 2 V 18 a 2 2 0 0 1 -2 2 H 7 a 2 2 0 0 1 -2 -2 V 6 a 2 2 0 0 1 2 -2 z M 9 9 H 15 M 9 13 H 15",
        "bell": "M 6 17 V 11 a 6 6 0 0 1 12 0 V 17 M 4 17 H 20 M 10 20.5 H 14",
        "alert": "M 12 6 V 13.5 M 12 17.6 V 18",
        "plus": "M 12 5 V 19 M 5 12 H 19",
        "star": "M 12 3.8 L 14.5 8.9 L 20.1 9.7 L 16 13.6 L 17 19.2 L 12 16.5 L 7 19.2 L 8 13.6 L 3.9 9.7 L 9.5 8.9 Z",
        "chevron": "M 9 6 L 15 12 L 9 18"
    })

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            strokeColor: glyph.color
            strokeWidth: glyph.stroke
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            scale: Qt.size(glyph.size / 24, glyph.size / 24)

            PathSvg {
                path: glyph.paths[glyph.name] || glyph.paths["agent"]
            }
        }
    }
}
