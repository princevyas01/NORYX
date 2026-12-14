import QtQuick

Rectangle {
    id: root
    property string text: ""
    property bool primary: false
    property bool danger: false
    property bool enabledButton: true
    signal clicked()

    implicitWidth: Math.max(96, btnLabel.implicitWidth + 26)
    implicitHeight: 32
    radius: 4
    opacity: enabledButton ? 1.0 : 0.45
    Accessible.role: Accessible.Button
    Accessible.name: root.text
    Accessible.onPressAction: if (root.enabledButton) root.clicked()

    color: {
        if (!enabledButton) return "#10141B"
        if (primary) return mouseArea.pressed ? "#B57816" : (mouseArea.containsMouse ? "#EDAA3B" : "#D68E1E")
        if (danger) return mouseArea.pressed ? "#471C17" : (mouseArea.containsMouse ? "#361714" : "#221110")
        return mouseArea.pressed ? "#1C2430" : (mouseArea.containsMouse ? "#171E28" : "#11161F")
    }
    border.width: 1
    border.color: {
        if (primary) return "#F2B857"
        if (danger) return "#75332A"
        return "#263142"
    }

    Text {
        id: btnLabel
        anchors.centerIn: parent
        text: root.text
        font.family: "Segoe UI"
        font.pixelSize: 12
        font.weight: root.primary ? Font.DemiBold : Font.Medium
        color: root.primary ? "#0B0D11" : (root.danger ? "#E29587" : "#DCE3EE")
    }

    MouseArea {
        id: mouseArea
        anchors.fill: parent
        enabled: root.enabledButton
        hoverEnabled: true
        cursorShape: root.enabledButton ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: root.clicked()
    }
}
