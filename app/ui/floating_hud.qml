import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import Noryx.Visual 1.0
import "components"

Window {
    id: hudWindow
    objectName: "floatingHudWindow"
    title: "NORYX Holographic HUD"
    width: 360
    height: 416
    visible: false
    color: "transparent"
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    x: Screen.desktopAvailableWidth - width - 36
    y: Math.max(40, Math.round((Screen.desktopAvailableHeight - height) * 0.48))

    Rectangle {
        id: frame
        anchors.fill: parent
        radius: 10
        color: "#F204060A"
        border.width: 1
        border.color: noryx.micMuted ? "#5A332C" : "#2D2212"

        // Drag area on top header
        MouseArea {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: 36
            cursorShape: Qt.SizeAllCursor
            onPressed: hudWindow.startSystemMove()
        }

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 12
            spacing: 6

            // Minimal HUD top strip
            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Text {
                    text: "NORYX"
                    color: "#E59A24"
                    font.family: "Segoe UI"
                    font.pixelSize: 12
                    font.letterSpacing: 2.0
                    font.weight: Font.DemiBold
                }

                StatusPill {
                    visible: noryx.previewMode
                    text: "PREVIEW"
                    tone: "amber"
                }

                StatusPill {
                    visible: noryx.micMuted && !noryx.previewMode
                    text: "MIC OFF"
                    tone: "blocked"
                }

                Item { Layout.fillWidth: true }

                Text {
                    text: noryx.hudRenderingActive ? noryx.hudFps.toFixed(1) + " FPS" : "SUSPENDED"
                    color: "#6C7788"
                    font.family: "Consolas"
                    font.pixelSize: 11
                }
            }

            // Procedural Golden Holographic Entity Container
            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true

                HoloEntity {
                    id: holoSphere
                    objectName: "holoSphereItem"
                    anchors.fill: parent
                }

                // Clear muted visual indicator when mic is stopped
                Rectangle {
                    visible: noryx.micMuted
                    anchors.bottom: parent.bottom
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottomMargin: 6
                    width: mutedLabel.implicitWidth + 18
                    height: 22
                    radius: 3
                    color: "#D9221210"
                    border.width: 1
                    border.color: "#7A342B"

                    Text {
                        id: mutedLabel
                        anchors.centerIn: parent
                        text: "MICROPHONE STOPPED"
                        color: "#E08272"
                        font.family: "Consolas"
                        font.pixelSize: 11
                        font.weight: Font.Bold
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                height: 1
                color: "#171D27"
            }

            // Bottom state & quick controls bar
            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    Text {
                        text: noryx.currentState + (noryx.subActivity !== "NONE" ? " · " + noryx.subActivity : "")
                        color: noryx.micMuted ? "#D97B6C" : "#F3C365"
                        font.family: "Consolas"
                        font.pixelSize: 12
                        font.weight: Font.Bold
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Text {
                        text: noryx.previewMode
                              ? "Diagnostics visual preview"
                              : (noryx.micMuted
                                 ? "NORYX muted (OS unchanged)"
                                 : (noryx.currentState === "WAKE_DETECTED"
                                    ? "Recognised: Hey Noryx"
                                    : (noryx.currentState === "CAPTURING_COMMAND"
                                       ? "Listening for command..."
                                       : (noryx.currentState === "VERIFYING_OWNER"
                                          ? "Verifying owner voice..."
                                          : (noryx.currentState === "RECOGNISING_SPEECH"
                                             ? (noryx.lastTranscript !== "" ? noryx.lastTranscript : "Transcribing locally...")
                                             : (noryx.paused
                                                ? "Wake monitor paused"
                                                : (noryx.wakeMonitoring
                                                   ? (noryx.ownerEnrolled ? "Wake ready: Hey Noryx" : "Enroll voice in Settings")
                                                   : (noryx.micCapturing
                                                      ? "WASAPI 16 kHz active"
                                                      : "Mic capture off"))))))))
                        color: noryx.micMuted ? "#D97B6C" : "#6C7788"
                        font.family: "Segoe UI"
                        font.pixelSize: 11
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }

                NoryxButton {
                    text: noryx.micMuted ? "Unmute" : "Mute"
                    implicitWidth: 66
                    implicitHeight: 26
                    danger: noryx.micMuted
                    onClicked: noryx.toggleMute()
                }

                NoryxButton {
                    text: "Hide"
                    implicitWidth: 54
                    implicitHeight: 26
                    onClicked: noryx.setHudVisible(false)
                }
            }
        }
    }
}
