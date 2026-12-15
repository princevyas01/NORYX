import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import Noryx.Visual 1.0
import "components"

Window {
    id: hudWindow
    objectName: "floatingHudWindow"
    title: "NORYX Holographic Entity"
    readonly property int sphereSize: Math.max(150, Math.min(360, Math.round(320 * (noryx.hudScale > 0 ? noryx.hudScale : 0.65))))
    width: sphereSize + 28
    height: sphereSize + 36
    visible: false
    color: "transparent"
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    x: Screen.desktopAvailableWidth - width - 32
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
            width: hudWindow.sphereSize
            height: hudWindow.sphereSize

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

        // Unobtrusive hover-only compact status / Listen / Size / Mute / Hide bar
        Rectangle {
            visible: hudHover.hovered
            anchors.bottom: parent.bottom
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottomMargin: 4
            width: Math.min(parent.width - 8, hoverRow.implicitWidth + 14)
            height: 26
            radius: 13
            color: "#CC0B0E14"
            border.width: 1
            border.color: "#44C6831E"

            RowLayout {
                id: hoverRow
                anchors.centerIn: parent
                spacing: 4

                Text {
                    text: noryx.continuousListening ? "LIVE" : (
                        noryx.currentState === "MICROPHONE_OFF" ? "OFF" :
                        noryx.currentState === "SPEAKING" ? "SPK" :
                        noryx.currentState === "EXECUTING" ? "RUN" :
                        noryx.currentState === "CAPTURING_COMMAND" ? "CAP" : "IDLE"
                    )
                    color: noryx.continuousListening ? "#5EDB96" : "#F5B84B"
                    font.family: "Consolas"
                    font.pixelSize: 9
                    font.weight: Font.Bold
                }

                NoryxButton {
                    text: noryx.continuousListening ? "Stop" : "Listen"
                    primary: !noryx.continuousListening
                    danger: noryx.continuousListening
                    implicitWidth: 46
                    implicitHeight: 19
                    enabledButton: !noryx.micMuted && noryx.micCapturing
                    onClicked: noryx.speakCommandNow()
                }

                NoryxButton {
                    text: noryx.hudCompact ? "L" : "S"
                    implicitWidth: 24
                    implicitHeight: 19
                    onClicked: noryx.toggleHudSize()
                }

                NoryxButton {
                    text: noryx.micMuted ? "Unmute" : "Mute"
                    implicitWidth: 46
                    implicitHeight: 19
                    danger: noryx.micMuted
                    onClicked: noryx.toggleMute()
                }

                NoryxButton {
                    text: "Hide"
                    implicitWidth: 36
                    implicitHeight: 19
                    onClicked: noryx.setHudVisible(false)
                }
            }
        }
    }
}
