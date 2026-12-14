import QtQuick

Rectangle {
    id: root
    property string text: ""
    property string tone: "neutral" // "active" | "amber" | "blocked" | "neutral"

    implicitWidth: labelText.implicitWidth + 16
    implicitHeight: 22
    radius: 3
    color: {
        if (tone === "active") return "#13261C"
        if (tone === "amber") return "#261B0A"
        if (tone === "blocked") return "#281412"
        return "#141922"
    }
    border.width: 1
    border.color: {
        if (tone === "active") return "#2E6A47"
        if (tone === "amber") return "#8A5B14"
        if (tone === "blocked") return "#783128"
        return "#232C3B"
    }

    Text {
        id: labelText
        anchors.centerIn: parent
        text: root.text
        font.family: "Consolas"
        font.pixelSize: 11
        font.weight: Font.Medium
        color: {
            if (root.tone === "active") return "#75C694"
            if (root.tone === "amber") return "#F5B84B"
            if (root.tone === "blocked") return "#DF7D6C"
            return "#8F9BAD"
        }
    }
}
