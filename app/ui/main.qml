import QtQuick

Item {
    id: root
    property alias controlWindow: controlLoader.item
    property alias hudWindow: hudLoader.item

    Loader {
        id: controlLoader
        source: "control_center.qml"
        active: true
    }

    Loader {
        id: hudLoader
        source: "floating_hud.qml"
        active: true
    }
}
