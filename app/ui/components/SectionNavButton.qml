import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root
    property string label: ""
    property bool active: false
    signal clicked()

    implicitHeight: 38
    Layout.fillWidth: true
    color: active ? "#151B24" : (mouseArea.containsMouse ? "#10151D" : "transparent")
    radius: 4
    Accessible.role: Accessible.Button
    Accessible.name: root.label
    Accessible.onPressAction: root.clicked()

    Rectangle {
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.topMargin: 7
        anchors.bottomMargin: 7
        width: 2
        radius: 1
        color: root.active ? "#E59A24" : "transparent"
    }

    Text {
        anchors.verticalCenter: parent.verticalCenter
        anchors.left: parent.left
        anchors.leftMargin: 16
        anchors.right: parent.right
        anchors.rightMargin: 10
        text: root.label
        color: root.active ? "#F4F7FB" : (mouseArea.containsMouse ? "#C8D1DF" : "#8793A4")
        font.family: "Segoe UI"
        font.pixelSize: 13
        font.weight: root.active ? Font.DemiBold : Font.Normal
        elide: Text.ElideRight
    }

    MouseArea {
        id: mouseArea
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }
}
