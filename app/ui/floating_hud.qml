import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import Noryx.Visual 1.0
import "components"

Window {
    id: hudWindow
    objectName: "floatingHudWindow"
    title: "NORYX Holographic Entity"
    width: 344
    height: 368
    visible: false
    color: "transparent"
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    x: Screen.desktopAvailableWidth - width - 44
    y: Math.max(40, Math.round((Screen.desktopAvailableHeight - height) * 0.46))

    // Cardless completely transparent root — desktop shows directly behind the particles
    Item {
        id: rootStage
        anchors.fill: parent

        HoverHandler {
            id: hudHover
        }

        // Pure 3D golden particle entity (direct drag anywhere on the sphere)
        HoloEntity {
            id: holoSphere
            objectName: "holoSphereItem"
            anchors.top: parent.top
            anchors.horizontalCenter: parent.horizontalCenter
            width: 332
            height: 332

            MouseArea {
                id: dragArea
                anchors.fill: parent
                acceptedButtons: Qt.LeftButton | Qt.RightButton
                cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                onPressed: (mouse) => {
                    if (mouse.button === Qt.RightButton) {
                        noryx.speakCommandNow()
                    } else {
                        hudWindow.startSystemMove()
                    }
                }
            }
        }

        // Required subtle external microphone-off indicator (never mimics active listening)
        Rectangle {
            visible: noryx.micMuted && !hudHover.hovered
            anchors.bottom: parent.bottom
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottomMargin: 6
            width: micOffText.implicitWidth + 18
            height: 22
            radius: 11
            color: "#CC180C0B"
            border.width: 1
            border.color: "#8E3A2F"

            Text {
                id: micOffText
                anchors.centerIn: parent
                text: "MIC OFF"
                color: "#F08C7C"
                font.family: "Consolas"
                font.pixelSize: 11
                font.weight: Font.Bold
            }
        }

        // Unobtrusive hover-only quick status / Mute / Hide bar (0 background chrome at rest)
        Rectangle {
            visible: hudHover.hovered
            anchors.bottom: parent.bottom
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottomMargin: 4
            width: hoverRow.implicitWidth + 16
            height: 28
            radius: 14
            color: "#CC0B0E14"
            border.width: 1
            border.color: "#44C6831E"

            RowLayout {
                id: hoverRow
                anchors.centerIn: parent
                spacing: 8

                Text {
                    text: noryx.currentState + (noryx.subActivity !== "NONE" ? " · " + noryx.subActivity : "")
                    color: "#F5B84B"
                    font.family: "Consolas"
                    font.pixelSize: 10
                    font.weight: Font.Bold
                }

                NoryxButton {
                    text: "Speak"
                    primary: true
                    implicitWidth: 48
                    implicitHeight: 20
                    enabledButton: !noryx.micMuted && noryx.micCapturing
                    onClicked: noryx.speakCommandNow()
                }

                NoryxButton {
                    text: noryx.micMuted ? "Unmute" : "Mute"
                    implicitWidth: 52
                    implicitHeight: 20
                    danger: noryx.micMuted
                    onClicked: noryx.toggleMute()
                }

                NoryxButton {
                    text: "Hide"
                    implicitWidth: 42
                    implicitHeight: 20
                    onClicked: noryx.setHudVisible(false)
                }
            }
        }
    }
}
