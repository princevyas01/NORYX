import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: root
    property string label: ""
    property string value: ""
    property string note: ""
    property string valueColor: "#E6ECF4"
    property bool showSeparator: true

    Layout.fillWidth: true
    spacing: 0

    RowLayout {
        Layout.fillWidth: true
        Layout.topMargin: 8
        Layout.bottomMargin: 8
        spacing: 12

        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 220
            spacing: 2
            Text {
                text: root.label
                color: "#B4BECC"
                font.family: "Segoe UI"
                font.pixelSize: 13
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
            }
            Text {
                visible: root.note.length > 0
                text: root.note
                color: "#6C7788"
                font.family: "Segoe UI"
                font.pixelSize: 11
                wrapMode: Text.WordWrap
                Layout.fillWidth: true
            }
        }

        Text {
            text: root.value
            color: root.valueColor
            font.family: "Consolas"
            font.pixelSize: 12
            font.weight: Font.Medium
            horizontalAlignment: Text.AlignRight
            Layout.maximumWidth: 460
            elide: Text.ElideRight
        }
    }

    Rectangle {
        visible: root.showSeparator
        Layout.fillWidth: true
        height: 1
        color: "#181F2A"
    }
}
