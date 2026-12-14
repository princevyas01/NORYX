import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import "components"

Window {
    id: ccWindow
    objectName: "controlCenterWindow"
    title: "NORYX — Control Center"
    width: 1080
    height: 700
    minimumWidth: 960
    minimumHeight: 620
    visible: true
    color: "#080A0E"

    property int currentSection: 0
    readonly property var sectionNames: [
        "Overview",
        "Voice",
        "Applications",
        "Local AI Integrations",
        "Permissions",
        "Performance",
        "Diagnostics"
    ]

    onClosing: function(close) {
        close.accepted = false
        ccWindow.visible = false
    }

    RowLayout {
        anchors.fill: parent
        spacing: 0

        // Left Navigation Rail
        Rectangle {
            Layout.preferredWidth: 220
            Layout.fillHeight: true
            color: "#0C1016"

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: 6

                // Brand Identity Header
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.bottomMargin: 12
                    spacing: 4

                    RowLayout {
                        spacing: 8
                        Rectangle {
                            width: 10
                            height: 10
                            radius: 5
                            color: noryx.micMuted ? "#C95B48" : "#E59A24"
                        }
                        Text {
                            text: "NORYX"
                            color: "#F4F7FB"
                            font.family: "Segoe UI"
                            font.pixelSize: 17
                            font.letterSpacing: 3.0
                            font.weight: Font.Bold
                        }
                    }
                    Text {
                        text: "LOCAL DESKTOP OPERATOR"
                        color: "#6C7788"
                        font.family: "Consolas"
                        font.pixelSize: 10
                        font.letterSpacing: 1.0
                    }
                }

                Rectangle {
                    Layout.fillWidth: true
                    height: 1
                    color: "#181F2B"
                    Layout.bottomMargin: 6
                }

                Repeater {
                    model: ccWindow.sectionNames
                    delegate: SectionNavButton {
                        required property int index
                        required property string modelData
                        label: modelData
                        active: ccWindow.currentSection === index
                        onClicked: ccWindow.currentSection = index
                    }
                }

                Item { Layout.fillHeight: true }

                Rectangle {
                    Layout.fillWidth: true
                    height: 1
                    color: "#181F2B"
                }

                // Bottom Rail Telemetry Summary
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.topMargin: 8
                    spacing: 6

                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            text: "STATE"
                            color: "#6C7788"
                            font.family: "Consolas"
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: noryx.currentState
                            color: noryx.micMuted ? "#DF7D6C" : "#F5B84B"
                            font.family: "Consolas"
                            font.pixelSize: 11
                            font.weight: Font.Bold
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            text: "NORYX RAM"
                            color: "#6C7788"
                            font.family: "Consolas"
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: noryx.procMemoryMb.toFixed(1) + " MB"
                            color: "#DCE3EE"
                            font.family: "Consolas"
                            font.pixelSize: 11
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Text {
                            text: "POLICY"
                            color: "#6C7788"
                            font.family: "Consolas"
                            font.pixelSize: 11
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: "LOCAL DESIGN"
                            color: "#8F9BAD"
                            font.family: "Consolas"
                            font.pixelSize: 11
                        }
                    }
                }
            }
        }

        // Thin vertical divider
        Rectangle {
            Layout.preferredWidth: 1
            Layout.fillHeight: true
            color: "#1A2230"
        }

        // Main Workspace Area
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 0

            // Top Context Bar
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 56
                color: "#0A0D12"

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 24
                    anchors.rightMargin: 24
                    spacing: 12

                    Text {
                        text: ccWindow.sectionNames[ccWindow.currentSection]
                        color: "#F1F5FA"
                        font.family: "Segoe UI"
                        font.pixelSize: 16
                        font.weight: Font.DemiBold
                    }

                    StatusPill {
                        text: "PHASES 4-5 VOICE + ASR"
                        tone: "amber"
                    }

                    StatusPill {
                        visible: noryx.previewMode
                        text: "VISUAL PREVIEW ACTIVE"
                        tone: "amber"
                    }

                    Item { Layout.fillWidth: true }

                    Text {
                        text: "Firewall isolation: Not enforced (Phase 10)"
                        color: "#768294"
                        font.family: "Consolas"
                        font.pixelSize: 11
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                height: 1
                color: "#1A2230"
            }

            // Section Content Stack
            StackLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                currentIndex: ccWindow.currentSection

                // =========================================================
                // 0. OVERVIEW
                // =========================================================
                ScrollView {
                    id: overviewScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: overviewScroll.availableWidth
                        spacing: 18

                        Item { height: 12 }

                        // Notice Banner
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: bannerCol.implicitHeight + 20
                            color: "#141008"
                            border.width: 1
                            border.color: "#4F3710"
                            radius: 4

                            ColumnLayout {
                                id: bannerCol
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 4
                                Text {
                                    text: noryx.phaseBanner
                                    color: "#F5C264"
                                    font.family: "Segoe UI"
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }
                                Text {
                                    text: "Status reason: " + noryx.stateReason
                                    color: "#9AA5B5"
                                    font.family: "Segoe UI"
                                    font.pixelSize: 12
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }
                            }
                        }

                        // Action Strip
                        RowLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 10

                            NoryxButton {
                                text: noryx.paused ? "Resume" : "Pause"
                                primary: noryx.paused
                                enabledButton: !noryx.micMuted
                                onClicked: noryx.togglePause()
                            }
                            NoryxButton {
                                text: noryx.activeListeningMode ? "Standby (IDLE)" : "Live Mic HUD (LISTENING)"
                                primary: noryx.activeListeningMode
                                enabledButton: !noryx.micMuted && noryx.micCapturing
                                onClicked: noryx.toggleListeningMode()
                            }
                            NoryxButton {
                                text: noryx.micMuted ? "Resume NORYX Mic" : "Mute NORYX Mic"
                                danger: noryx.micMuted
                                onClicked: noryx.toggleMute()
                            }
                            NoryxButton {
                                text: noryx.hudVisible ? "Hide Floating HUD" : "Show Floating HUD"
                                primary: !noryx.hudVisible
                                onClicked: noryx.toggleHud()
                            }
                            Item { Layout.fillWidth: true }
                            NoryxButton {
                                text: "Quit NORYX"
                                danger: true
                                onClicked: noryx.requestShutdown()
                            }
                        }

                        // Condition Grid
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Text {
                                text: "SYSTEM CONDITION"
                                color: "#8793A4"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }

                            MetricRow {
                                label: "Desktop Shell & Controller"
                                value: "RUNNING"
                                valueColor: "#75C694"
                                note: "PySide6 Qt Quick D3D11 RHI + Windows Tray"
                            }
                            MetricRow {
                                label: "Assistant State"
                                value: noryx.currentState + (noryx.previewMode ? " (PREVIEW)" : "")
                                valueColor: noryx.micMuted ? "#DF7D6C" : "#F5B84B"
                                note: noryx.stateReason
                            }
                            MetricRow {
                                label: "NORYX Microphone Capture (WASAPI)"
                                value: noryx.micMuted
                                       ? "STOPPED (Stream Closed · Buffer Cleared)"
                                       : (noryx.micCapturing
                                          ? ("ACTIVE (16 kHz Mono · " + noryx.activeDeviceName + ")")
                                          : ("UNAVAILABLE (" + (noryx.lastAudioError !== "" ? noryx.lastAudioError : "No stream") + ")"))
                                valueColor: noryx.micMuted ? "#DF7D6C" : (noryx.micCapturing ? "#75C694" : "#DF7D6C")
                                note: "NORYX-only capture control. Windows OS Global Mic Privacy: " + noryx.windowsMicPrivacy
                            }
                            MetricRow {
                                label: "Global Microphone Shortcut"
                                value: noryx.hotkeyRegistered ? "Ctrl + Alt + M (Active)" : "Ctrl + Alt + M (Unavailable)"
                                valueColor: noryx.hotkeyRegistered ? "#75C694" : "#DF7D6C"
                                note: noryx.hotkeyStatus
                            }
                            MetricRow {
                                label: "Wake-Word Monitor (\"Hey Noryx\")"
                                value: noryx.currentState === "WAKE_DETECTED"
                                       ? ("TRIGGERED (" + noryx.lastWakeKeyword + " · " + noryx.wakeEventLatencyMs.toFixed(1) + " ms)")
                                       : (noryx.wakeMonitoring
                                          ? ("MONITORING (1 CPU Thread · Count: " + noryx.wakeCount + ")")
                                          : (noryx.wakeLoaded ? "SUSPENDED (" + noryx.wakeStatusText + ")" : ("UNLOADED (" + noryx.wakeStatusText + ")")))
                                valueColor: noryx.currentState === "WAKE_DETECTED"
                                            ? "#F7CB6B"
                                            : (noryx.wakeMonitoring ? "#75C694" : "#8F9BAD")
                                note: noryx.ownerEnrolled ? "Gated behind owner voice verification." : "Requires owner enrollment before ASR runs."
                            }
                            MetricRow {
                                label: "Owner Voice Profile"
                                value: noryx.ownerEnrolled ? "ENROLLED (DPAPI Protected)" : "NOT ENROLLED (Activation Locked)"
                                valueColor: noryx.ownerEnrolled ? "#75C694" : "#DF7D6C"
                                note: noryx.ownerProfileDetail + " (Cosine threshold " + noryx.speakerThreshold.toFixed(2) + ")"
                            }
                            MetricRow {
                                label: "Local Speech & Language Models"
                                value: (noryx.wakeLoaded ? "KWS INT8 Loaded" : "KWS Unloaded")
                                       + " · " + (noryx.speakerLoaded ? "WeSpeaker Loaded" : "WeSpeaker Idle")
                                       + " · " + (noryx.asrLoaded ? "Whisper base.en INT8 Loaded" : "ASR On-Demand")
                                       + " · LLM / TTS Pending (Phases 6-7)"
                                valueColor: "#B4BECC"
                                note: "Standby runs only KWS (1 thread); Whisper base.en ASR runs only AFTER owner verification succeeds"
                            }
                            MetricRow {
                                label: "Latest Verified Transcript (Phase 5)"
                                value: noryx.lastTranscript !== "" ? ("\"" + noryx.lastTranscript + "\"") : "None yet (Intent routing unlocks Phase 6)"
                                valueColor: noryx.lastTranscript !== "" ? "#F5B84B" : "#8F9BAD"
                                note: "ASR: " + noryx.asrStatusText
                            }
                            MetricRow {
                                label: "Current Task"
                                value: noryx.activeTaskText
                                valueColor: "#B4BECC"
                            }
                            MetricRow {
                                label: "NORYX Process Memory / CPU"
                                value: noryx.procMemoryMb.toFixed(1) + " MB  |  " + noryx.procCpuPct.toFixed(1) + "% CPU"
                                valueColor: "#E6ECF4"
                                note: "System Available RAM: " + noryx.sysAvailGb.toFixed(2) + " GB / " + noryx.sysTotalGb.toFixed(2) + " GB"
                                showSeparator: false
                            }
                        }

                        Item { height: 16 }
                    }
                }

                // =========================================================
                // 1. VOICE
                // =========================================================
                ScrollView {
                    id: voiceScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: voiceScroll.availableWidth
                        spacing: 14

                        Item { height: 12 }

                        Text {
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            text: "Phase 2 shared Windows WASAPI 16 kHz mono capture pipeline with a fixed in-memory ring buffer (zero disk recording). Muting NORYX closes only NORYX's own capture stream and discards buffered audio; Windows global microphone privacy settings for other applications are never modified."
                            color: "#8E99AA"
                            font.pixelSize: 13
                            wrapMode: Text.WordWrap
                            Layout.fillWidth: true
                        }

                        // Microphone Control Buttons
                        RowLayout {
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 10
                            NoryxButton {
                                text: noryx.micMuted ? "Resume NORYX Mic (Ctrl+Alt+M)" : "Mute NORYX Mic (Ctrl+Alt+M)"
                                danger: noryx.micMuted
                                onClicked: noryx.toggleMute()
                            }
                            NoryxButton {
                                text: noryx.activeListeningMode ? "Exit Live HUD Reactivity" : "Test Live Mic on HUD"
                                primary: noryx.activeListeningMode
                                enabledButton: !noryx.micMuted && noryx.micCapturing
                                onClicked: noryx.toggleListeningMode()
                            }
                            NoryxButton {
                                text: "Refresh WASAPI Devices"
                                onClicked: noryx.refreshAudioDevices()
                            }
                        }

                        // Live Input-Level Meter (Real 16 kHz Pipeline RMS / dBFS)
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 6

                            RowLayout {
                                Layout.fillWidth: true
                                Text {
                                    text: "LIVE MICROPHONE INPUT LEVEL (16 KHZ MONO)"
                                    color: "#6C7788"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.letterSpacing: 1.0
                                }
                                Item { Layout.fillWidth: true }
                                Text {
                                    text: noryx.micCapturing
                                          ? (noryx.micDbfs.toFixed(1) + " dBFS  |  RMS " + noryx.micRms.toFixed(4))
                                          : (noryx.micMuted ? "NORYX STREAM STOPPED (0.0 RMS)" : "CAPTURE INACTIVE")
                                    color: noryx.micCapturing ? "#F5B84B" : "#DF7D6C"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.weight: Font.Bold
                                }
                            }

                            Rectangle {
                                Layout.fillWidth: true
                                height: 14
                                color: "#0B1018"
                                border.width: 1
                                border.color: "#1E2634"
                                radius: 2
                                clip: true

                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    anchors.margins: 2
                                    width: Math.max(0, Math.min(parent.width - 4, (parent.width - 4) * (noryx.micCapturing ? noryx.micEnergyLevel : 0.0)))
                                    radius: 1
                                    color: noryx.micCapturing
                                           ? (noryx.micEnergyLevel > 0.72 ? "#F7CB6B" : "#E59A24")
                                           : "#5A332E"
                                    Behavior on width {
                                        NumberAnimation { duration: 45 }
                                    }
                                }
                            }
                        }

                        // WASAPI Input Device Discovery & Selection
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 6

                            Text {
                                text: "WASAPI INPUT DEVICES (" + noryx.audioDeviceItems.length + " DETECTED)"
                                color: "#6C7788"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                font.letterSpacing: 1.0
                            }

                            Text {
                                visible: noryx.audioDeviceItems.length === 0
                                text: "No active Windows WASAPI microphone input devices detected."
                                color: "#DF7D6C"
                                font.pixelSize: 12
                            }

                            Repeater {
                                model: noryx.audioDeviceItems
                                delegate: Rectangle {
                                    required property var modelData
                                    readonly property bool isSelected: modelData.index === noryx.activeDeviceIndex
                                    Layout.fillWidth: true
                                    height: 44
                                    color: isSelected ? "#141D2B" : (devMouse.containsMouse ? "#111722" : "#0C1017")
                                    border.width: 1
                                    border.color: isSelected ? "#C6831E" : "#1C2432"
                                    radius: 3

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 12
                                        anchors.rightMargin: 12
                                        spacing: 10

                                        Rectangle {
                                            width: 8
                                            height: 8
                                            radius: 4
                                            color: isSelected ? "#F5B84B" : "#3A4557"
                                        }

                                        Text {
                                            text: modelData.name
                                            color: isSelected ? "#F4F7FB" : "#B8C2D1"
                                            font.family: "Segoe UI"
                                            font.pixelSize: 12
                                            font.weight: isSelected ? Font.DemiBold : Font.Normal
                                            elide: Text.ElideRight
                                            Layout.fillWidth: true
                                        }

                                        Text {
                                            text: Math.round(modelData.default_samplerate) + " Hz · " + modelData.max_input_channels + " ch"
                                            color: "#7E8B9E"
                                            font.family: "Consolas"
                                            font.pixelSize: 11
                                        }

                                        Text {
                                            text: isSelected
                                                  ? (noryx.micCapturing ? "[ACTIVE]" : "[SELECTED]")
                                                  : (modelData.is_default ? "[DEFAULT]" : "[SELECT]")
                                            color: isSelected ? "#F5B84B" : "#6C7788"
                                            font.family: "Consolas"
                                            font.pixelSize: 11
                                            font.weight: isSelected ? Font.Bold : Font.Normal
                                        }
                                    }

                                    MouseArea {
                                        id: devMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: noryx.selectAudioDevice(modelData.index)
                                    }
                                }
                            }
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow {
                                label: "NORYX Audio Stream"
                                value: noryx.micMuted
                                       ? "Stopped (Device Released)"
                                       : (noryx.micCapturing
                                          ? (noryx.activeDeviceName + " (" + noryx.activeNativeSampleRate + " Hz -> 16000 Hz Mono)")
                                          : ("Stopped / Error: " + (noryx.lastAudioError !== "" ? noryx.lastAudioError : "No device")))
                                valueColor: noryx.micMuted ? "#DF7D6C" : (noryx.micCapturing ? "#75C694" : "#DF7D6C")
                                note: "Single shared PortAudio/WASAPI capture stream; never opens duplicate streams"
                            }
                            MetricRow {
                                label: "Windows Global Microphone Privacy"
                                value: noryx.windowsMicPrivacy
                                valueColor: "#B4BECC"
                                note: "OS-wide Windows ConsentStore setting. NORYX mute disables only NORYX capture, never other apps."
                            }
                            MetricRow {
                                label: "In-Memory Ring Buffer"
                                value: noryx.micCapturing
                                       ? (noryx.audioBufferKb.toFixed(1) + " KB fixed · " + noryx.audioBufferedSeconds.toFixed(2) + " s buffered")
                                       : "0.00 s buffered (Cleared · Fixed RAM: " + noryx.audioBufferKb.toFixed(1) + " KB)"
                                valueColor: "#E6ECF4"
                                note: "Zero disk writes; old samples overwrite cleanly and buffer zeros immediately on mute"
                            }
                            MetricRow {
                                label: "Global Microphone Shortcut"
                                value: noryx.hotkeyRegistered ? "Ctrl + Alt + M (Registered)" : "Ctrl + Alt + M (Registration Failed)"
                                valueColor: noryx.hotkeyRegistered ? "#75C694" : "#DF7D6C"
                                note: noryx.hotkeyStatus
                            }
                            MetricRow {
                                label: "Wake-Word Detector (\"Hey Noryx\")"
                                value: noryx.wakeLoaded
                                       ? ((noryx.wakeMonitoring ? "MONITORING" : "SUSPENDED") + " · Detections: " + noryx.wakeCount + " (Last: " + noryx.lastWakeTime + ")")
                                       : ("Unavailable: " + noryx.wakeStatusText)
                                valueColor: noryx.currentState === "WAKE_DETECTED"
                                            ? "#F7CB6B"
                                            : (noryx.wakeMonitoring ? "#75C694" : (noryx.wakeLoaded ? "#B4BECC" : "#DF7D6C"))
                                note: "Sherpa-ONNX GigaSpeech 3.3M INT8 (1 CPU thread) · Triggers CAPTURING_COMMAND only when owner enrolled"
                            }
                            MetricRow {
                                label: "Owner Voice Verification (Phase 4)"
                                value: noryx.ownerEnrolled
                                       ? ("ENROLLED · Last: " + noryx.lastVerifyStatus + " (" + noryx.lastVerifyScore.toFixed(3) + ")")
                                       : "NOT ENROLLED (Voice Activation Blocked)"
                                valueColor: noryx.ownerEnrolled ? "#75C694" : "#DF7D6C"
                                note: noryx.ownerProfileDetail + " · Speaker verification reduces unauthorized activation but is not replay-proof biometric auth."
                            }
                            MetricRow {
                                label: "Local Speech Recognition (Phase 5)"
                                value: noryx.lastTranscript !== ""
                                       ? ("\"" + noryx.lastTranscript + "\" (" + noryx.asrLatencyMs.toFixed(0) + " ms)")
                                       : noryx.asrStatusText
                                valueColor: noryx.lastTranscript !== "" ? "#F5B84B" : "#B4BECC"
                                note: "Silero VAD (850 ms trailing silence) -> Owner Verify -> Whisper base.en INT8 (Execution unlocks Phases 6-8)"
                            }
                            MetricRow {
                                label: "Default Male TTS Voice"
                                value: "am_michael (Phase 7)"
                                valueColor: "#F5B84B"
                                note: "Available candidates in Phase 7: " + noryx.maleVoiceOptions.join(", ")
                                showSeparator: false
                            }
                        }

                        // Guided Owner Voice Enrollment Panel (8-10 Recordings in Memory -> DPAPI Vector)
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: enrollCol.implicitHeight + 24
                            color: "#0C1016"
                            border.width: 1
                            border.color: noryx.enrollmentActive ? "#C6831E" : "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: enrollCol
                                anchors.fill: parent
                                anchors.margins: 12
                                spacing: 10

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "OWNER VOICE ENROLLMENT & VERIFICATION (WESPEAKER + WINDOWS DPAPI)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: noryx.enrollmentActive
                                              ? ("Sample " + noryx.enrollStep + " / " + noryx.enrollRequired)
                                              : (noryx.ownerEnrolled ? "PROFILE ACTIVE" : "UNENROLLED")
                                        color: noryx.ownerEnrolled ? "#75C694" : "#B4BECC"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                }

                                Text {
                                    visible: noryx.enrollmentActive
                                    text: "Prompt " + Math.min(noryx.enrollStep + 1, noryx.enrollRequired) + ": \"" + noryx.currentEnrollPrompt + "\""
                                    color: "#F4F7FB"
                                    font.family: "Segoe UI"
                                    font.pixelSize: 13
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                Text {
                                    text: noryx.enrollmentActive
                                          ? noryx.enrollStatusMsg
                                          : ("8 natural recordings are processed in memory via Silero VAD + WeSpeaker, aggregated into a DPAPI-encrypted reference vector, and raw audio is immediately discarded.")
                                    color: "#8E99AA"
                                    font.pixelSize: 12
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                RowLayout {
                                    spacing: 10
                                    NoryxButton {
                                        visible: !noryx.enrollmentActive
                                        text: noryx.ownerEnrolled ? "Re-Enroll Owner Voice" : "Enroll Owner Voice (8 Samples)"
                                        primary: !noryx.ownerEnrolled
                                        enabledButton: noryx.micCapturing && !noryx.micMuted
                                        onClicked: noryx.startVoiceEnrollment()
                                    }
                                    NoryxButton {
                                        visible: noryx.enrollmentActive && noryx.enrollStep < noryx.enrollRequired
                                        text: noryx.enrollCapturing ? "Recording..." : ("Record Sample " + (noryx.enrollStep + 1) + "/" + noryx.enrollRequired)
                                        primary: true
                                        enabledButton: !noryx.enrollCapturing && noryx.micCapturing
                                        onClicked: noryx.captureEnrollmentSample()
                                    }
                                    NoryxButton {
                                        visible: noryx.enrollmentActive && noryx.enrollStep >= noryx.enrollRequired
                                        text: "Save Protected Profile (DPAPI)"
                                        primary: true
                                        onClicked: noryx.completeVoiceEnrollment()
                                    }
                                    NoryxButton {
                                        visible: noryx.enrollmentActive
                                        text: "Cancel Enrollment"
                                        onClicked: noryx.cancelVoiceEnrollment()
                                    }
                                    NoryxButton {
                                        visible: !noryx.enrollmentActive && noryx.ownerEnrolled
                                        text: noryx.verifyTestCapturing ? "Listening..." : "Test Voice Verification"
                                        enabledButton: noryx.micCapturing && !noryx.verifyTestCapturing
                                        onClicked: noryx.testVoiceVerification()
                                    }
                                    NoryxButton {
                                        visible: !noryx.enrollmentActive && noryx.ownerEnrolled
                                        text: "Remove Profile"
                                        danger: true
                                        onClicked: noryx.removeVoiceProfile()
                                    }
                                    NoryxButton { text: "Preview Male Voice (Phase 7)"; enabledButton: false }
                                }
                            }
                        }

                        Item { height: 16 }
                    }
                }

                // =========================================================
                // 2. APPLICATIONS
                // =========================================================
                ScrollView {
                    id: appsScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: appsScroll.availableWidth
                        spacing: 12

                        Item { height: 12 }

                        RowLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            Text {
                                text: "Validated local application registry (config/applications.json). Path resolution reflects actual Windows checks on disk; launching unlocks in Phase 8."
                                color: "#8E99AA"
                                font.pixelSize: 13
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                            NoryxButton {
                                text: "Rescan Paths"
                                onClicked: noryx.refreshApplications()
                            }
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }

                            Repeater {
                                model: noryx.applicationItems
                                delegate: ColumnLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    spacing: 0

                                    RowLayout {
                                        Layout.fillWidth: true
                                        Layout.topMargin: 10
                                        Layout.bottomMargin: 10
                                        spacing: 12

                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 2
                                            RowLayout {
                                                spacing: 8
                                                Text {
                                                    text: modelData.display_name
                                                    color: "#E6ECF4"
                                                    font.pixelSize: 13
                                                    font.weight: Font.DemiBold
                                                }
                                                Text {
                                                    text: "[" + modelData.id + " · " + modelData.window_backend + "]"
                                                    color: "#6C7788"
                                                    font.family: "Consolas"
                                                    font.pixelSize: 11
                                                }
                                            }
                                            Text {
                                                text: modelData.resolved_target
                                                color: "#8793A4"
                                                font.family: "Consolas"
                                                font.pixelSize: 11
                                                elide: Text.ElideMiddle
                                                Layout.fillWidth: true
                                            }
                                        }

                                        StatusPill {
                                            text: modelData.available ? "FOUND" : "MISSING"
                                            tone: modelData.available ? "active" : "blocked"
                                        }

                                        NoryxButton {
                                            text: "Launch (Phase 8)"
                                            enabledButton: false
                                            implicitHeight: 26
                                        }
                                    }

                                    Rectangle { Layout.fillWidth: true; height: 1; color: "#181F2A" }
                                }
                            }
                        }

                        Item { height: 16 }
                    }
                }

                // =========================================================
                // 3. LOCAL AI INTEGRATIONS
                // =========================================================
                ScrollView {
                    id: localAiScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: localAiScroll.availableWidth
                        spacing: 14

                        Item { height: 12 }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow {
                                label: "Permitted Network Scope"
                                value: "127.0.0.1 / localhost / ::1 ONLY"
                                valueColor: "#75C694"
                                note: "Any external host or external HTTP redirect is rejected by policy"
                            }
                            MetricRow {
                                label: "Configured Local AI Destinations"
                                value: "0 configured (Phase 9)"
                                valueColor: "#8F9BAD"
                                note: "Isolated Playwright loopback integration and on-screen upload confirmation unlock in Phase 9"
                            }
                            MetricRow {
                                label: "Remote AI Services (ChatGPT, Gemini, Claude)"
                                value: "PERMANENTLY DISABLED"
                                valueColor: "#DF7D6C"
                                note: "No remote AI service setting or external upload switch exists"
                                showSeparator: false
                            }
                        }
                    }
                }

                // =========================================================
                // 4. PERMISSIONS
                // =========================================================
                ScrollView {
                    id: permsScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: permsScroll.availableWidth
                        spacing: 16

                        Item { height: 12 }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Text {
                                text: "PERMANENTLY BLOCKED (CENTRAL POLICY ENGINE — NOT OVERRIDABLE BY VOICE OR LLM)"
                                color: "#DF7D6C"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#2F1D1A" }

                            Repeater {
                                model: noryx.prohibitedOperations
                                delegate: MetricRow {
                                    required property var modelData
                                    label: modelData.name
                                    value: modelData.policy
                                    valueColor: "#DF7D6C"
                                }
                            }
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Text {
                                text: "PERMITTED LOCAL OPERATIONS (PHASE-GATED)"
                                color: "#75C694"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }

                            Repeater {
                                model: noryx.permittedOperations
                                delegate: MetricRow {
                                    required property var modelData
                                    label: modelData.name
                                    value: modelData.phase
                                    valueColor: "#F5B84B"
                                }
                            }
                        }

                        Item { height: 16 }
                    }
                }

                // =========================================================
                // 5. PERFORMANCE
                // =========================================================
                ScrollView {
                    id: perfScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: perfScroll.availableWidth
                        spacing: 14

                        Item { height: 12 }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Text {
                                text: "NORYX PROCESS RESOURCES (LIVE PSUTIL)"
                                color: "#8793A4"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }

                            MetricRow {
                                label: "NORYX Working Set Memory"
                                value: noryx.procMemoryMb.toFixed(1) + " MB  (Target < 350 MB idle)"
                                valueColor: noryx.procMemoryMb < 350 ? "#75C694" : "#F5B84B"
                            }
                            MetricRow {
                                label: "NORYX Private Bytes"
                                value: noryx.procPrivateMb.toFixed(1) + " MB"
                                note: "Private committed memory (RAM/pagefile-backed), distinct from resident Working Set"
                            }
                            MetricRow {
                                label: "NORYX CPU Utilization (System-wide)"
                                value: noryx.procCpuPct.toFixed(1) + " %"
                            }
                            MetricRow {
                                label: "Holographic HUD Frame Rate"
                                value: noryx.hudRenderingActive ? (noryx.hudFps.toFixed(1) + " FPS (Target 24-30 FPS)") : "0.0 FPS (Suspended)"
                                valueColor: noryx.hudRenderingActive ? "#F5B84B" : "#8F9BAD"
                            }
                            MetricRow {
                                label: "Operating System RAM (All Apps)"
                                value: noryx.sysAvailGb.toFixed(2) + " GB free of " + noryx.sysTotalGb.toFixed(2) + " GB (" + noryx.sysUsedPct.toFixed(1) + "% used)"
                            }
                            MetricRow {
                                label: "OS Memory Safety Reserve (3.0 GB)"
                                value: noryx.safetyReserveOk ? "HEALTHY (>= 3.0 GB free)" : "LOW MEMORY PRESSURE"
                                valueColor: noryx.safetyReserveOk ? "#75C694" : "#DF7D6C"
                            }
                            MetricRow {
                                label: "Audio Ring Buffer (In-Memory)"
                                value: noryx.audioBufferKb.toFixed(1) + " KB fixed (" + noryx.audioBufferedSeconds.toFixed(2) + " s active)"
                                valueColor: noryx.micCapturing ? "#75C694" : "#8F9BAD"
                                note: "16 kHz mono float32 circular buffer; discarded immediately on mute"
                            }
                            MetricRow {
                                label: "Model Residency"
                                value: (noryx.wakeLoaded ? "KWS: Loaded (INT8 · 1 thread)" : "KWS: Unloaded")
                                       + " · " + (noryx.speakerLoaded ? "Speaker: Loaded" : "Speaker: Unloaded")
                                       + " · " + (noryx.asrLoaded ? "ASR: Whisper base.en INT8" : "ASR: On-Demand")
                                       + " · LLM: Unloaded · TTS: Unloaded"
                                valueColor: noryx.wakeLoaded ? "#F5B84B" : "#8F9BAD"
                                showSeparator: false
                            }
                        }
                    }
                }

                // =========================================================
                // 6. DIAGNOSTICS
                // =========================================================
                ScrollView {
                    id: diagScroll
                    clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: diagScroll.availableWidth
                        spacing: 14

                        Item { height: 12 }

                        // Visual State Preview Console (Phase 1 Verification)
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: previewCol.implicitHeight + 24
                            color: "#0C1016"
                            border.width: 1
                            border.color: noryx.previewMode ? "#7A5216" : "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: previewCol
                                anchors.fill: parent
                                anchors.margins: 12
                                spacing: 10

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "PHASE 1 VISUAL STATE PREVIEW (HOLOGRAPHIC ENTITY INSPECTION)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    NoryxButton {
                                        text: "Return to Real Standby"
                                        primary: noryx.previewMode
                                        implicitHeight: 26
                                        onClicked: noryx.resetPreviewState()
                                    }
                                }

                                Text {
                                    text: "Select a state to inspect the procedural sphere transitions without simulating voice recognition."
                                    color: "#8793A4"
                                    font.pixelSize: 12
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    NoryxButton { text: "IDLE"; implicitHeight: 28; onClicked: noryx.previewVisualState("IDLE", "NONE") }
                                    NoryxButton { text: "LISTENING"; implicitHeight: 28; onClicked: noryx.previewVisualState("LISTENING", "NONE") }
                                    NoryxButton { text: "WAKE_DETECTED"; implicitHeight: 28; onClicked: noryx.previewVisualState("WAKE_DETECTED", "NONE") }
                                    NoryxButton { text: "VERIFYING_OWNER"; implicitHeight: 28; onClicked: noryx.previewVisualState("VERIFYING_OWNER", "NONE") }
                                    NoryxButton { text: "RECOGNISING_SPEECH"; implicitHeight: 28; onClicked: noryx.previewVisualState("RECOGNISING_SPEECH", "NONE") }
                                    NoryxButton { text: "INTERPRETING_COMMAND"; implicitHeight: 28; onClicked: noryx.previewVisualState("INTERPRETING_COMMAND", "NONE") }
                                    NoryxButton { text: "EXECUTING"; implicitHeight: 28; onClicked: noryx.previewVisualState("EXECUTING", "NONE") }
                                    NoryxButton { text: "FILE_SEARCH"; implicitHeight: 28; onClicked: noryx.previewVisualState("EXECUTING", "FILE_SEARCH") }
                                    NoryxButton { text: "LOCAL_UPLOAD"; implicitHeight: 28; onClicked: noryx.previewVisualState("EXECUTING", "LOCAL_UPLOAD") }
                                    NoryxButton { text: "SPEAKING"; implicitHeight: 28; onClicked: noryx.previewVisualState("SPEAKING", "NONE") }
                                    NoryxButton { text: "PAUSED"; implicitHeight: 28; onClicked: noryx.previewVisualState("PAUSED", "NONE") }
                                    NoryxButton { text: "MICROPHONE_OFF"; implicitHeight: 28; onClicked: noryx.previewVisualState("MICROPHONE_OFF", "NONE") }
                                    NoryxButton { text: "ERROR"; implicitHeight: 28; danger: true; onClicked: noryx.previewVisualState("ERROR", "NONE") }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 12
                                    Text {
                                        text: "Preview Signal Amplitude (LISTENING / SPEAKING):"
                                        color: "#8793A4"
                                        font.pixelSize: 12
                                    }
                                    Slider {
                                        id: sigSlider
                                        Layout.fillWidth: true
                                        from: 0.0
                                        to: 1.0
                                        value: noryx.previewSignalLevel
                                        onMoved: noryx.previewSignalLevel = value
                                        background: Rectangle {
                                            x: sigSlider.leftPadding
                                            y: sigSlider.topPadding + sigSlider.availableHeight / 2 - height / 2
                                            implicitWidth: 200
                                            implicitHeight: 4
                                            width: sigSlider.availableWidth
                                            height: implicitHeight
                                            radius: 2
                                            color: "#1B2330"
                                            Rectangle {
                                                width: sigSlider.visualPosition * parent.width
                                                height: parent.height
                                                color: "#E59A24"
                                                radius: 2
                                            }
                                        }
                                        handle: Rectangle {
                                            x: sigSlider.leftPadding + sigSlider.visualPosition * (sigSlider.availableWidth - width)
                                            y: sigSlider.topPadding + sigSlider.availableHeight / 2 - height / 2
                                            implicitWidth: 14
                                            implicitHeight: 14
                                            radius: 7
                                            color: sigSlider.pressed ? "#FFF2B2" : "#F5B84B"
                                            border.color: "#8A5B14"
                                        }
                                    }
                                    Text {
                                        text: Math.round(noryx.previewSignalLevel * 100) + "%"
                                        color: "#E6ECF4"
                                        font.family: "Consolas"
                                        font.pixelSize: 12
                                    }
                                }
                            }
                        }

                        // Pipeline Latencies (Honest per-phase readiness)
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0
                            Text {
                                text: "PIPELINE LATENCIES (PHASES 3-5 LIVE · PHASES 6-8 PENDING)"
                                color: "#8793A4"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow {
                                label: "Wake-Word Detection (KWS INT8 · 1 Thread)"
                                value: noryx.wakeLoaded
                                       ? ("Frame avg: " + noryx.wakeAvgDecodeMs.toFixed(2) + " ms  |  Hits: " + noryx.wakeCount
                                          + (noryx.wakeCount > 0 ? ("  |  Last trigger dispatch: " + noryx.wakeEventLatencyMs.toFixed(2) + " ms") : ""))
                                       : "Not loaded"
                                valueColor: noryx.wakeLoaded ? "#75C694" : "#8F9BAD"
                                note: "Continuous 30 ms standby chunk decode latency & end-of-phrase event dispatch"
                            }
                            MetricRow {
                                label: "Owner Speaker Verification (WeSpeaker)"
                                value: noryx.lastVerifyMs > 0
                                       ? (noryx.lastVerifyStatus + " | Cosine: " + noryx.lastVerifyScore.toFixed(3) + " | " + noryx.lastVerifyMs.toFixed(1) + " ms")
                                       : (noryx.ownerEnrolled ? "Ready (no runtime verification run yet)" : "Not enrolled")
                                valueColor: noryx.lastVerifyStatus.indexOf("VERIFIED") >= 0 || noryx.lastVerifyStatus.indexOf("PASSED") >= 0
                                            ? "#75C694"
                                            : (noryx.lastVerifyStatus.indexOf("REJECTED") >= 0 ? "#DF7D6C" : "#8F9BAD")
                                note: "Threshold " + noryx.speakerThreshold.toFixed(2) + " (Silero VAD-trimmed cosine against DPAPI profile)"
                            }
                            MetricRow {
                                label: "Speech Recognition (Whisper base.en INT8)"
                                value: noryx.asrLatencyMs > 0
                                       ? ("ASR: " + noryx.asrLatencyMs.toFixed(1) + " ms | VAD Window: " + noryx.vadCaptureMs.toFixed(0) + " ms | \"" + noryx.lastTranscript + "\"")
                                       : noryx.asrStatusText
                                valueColor: noryx.asrLatencyMs > 0 ? "#F5B84B" : "#8F9BAD"
                                note: "Executes strictly AFTER owner verification succeeds"
                            }
                            MetricRow { label: "LLM / Action / TTS"; value: "Not measured (Phases 6-8 pending)"; valueColor: "#8F9BAD"; showSeparator: false }
                        }

                        // Event Log
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 4

                            Text {
                                text: "RECENT LOCAL EVENTS (NO PRIVATE AUDIO OR FILE CONTENTS)"
                                color: "#8793A4"
                                font.family: "Consolas"
                                font.pixelSize: 11
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }

                            Repeater {
                                model: noryx.logItems
                                delegate: RowLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    spacing: 10
                                    Text {
                                        text: modelData.timestamp
                                        color: "#6C7788"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                    Text {
                                        text: "[" + modelData.component + "]"
                                        color: "#E59A24"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                    Text {
                                        text: modelData.message
                                        color: "#C9D2DF"
                                        font.family: "Segoe UI"
                                        font.pixelSize: 12
                                        wrapMode: Text.WordWrap
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                        }

                        Item { height: 20 }
                    }
                }
            }
        }
    }
}
