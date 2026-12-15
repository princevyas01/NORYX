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
    property int selectedAuditionVoiceIdx: 0
    property int selectedAuditionSentenceIdx: 0
    property string newAiMode: "playwright_dom"
    property bool aiOfflineChecked: true
    property bool aiNoCloudChecked: true
    property bool aiNoSyncChecked: true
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
                        text: "PHASE 10 · AUDITED LOCAL OPERATOR"
                        tone: "amber"
                    }

                    StatusPill {
                        visible: noryx.previewMode
                        text: "VISUAL PREVIEW ACTIVE"
                        tone: "amber"
                    }

                    Item { Layout.fillWidth: true }

                    Text {
                        text: "Firewall: " + noryx.firewallStatusLabel
                        color: noryx.firewallEnforced ? "#75C694" : "#768294"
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
                        Flow {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 10

                            NoryxButton {
                                text: noryx.continuousListening ? "Stop Listening" : "Listen Continuously (Ctrl+Alt+N)"
                                primary: !noryx.continuousListening
                                danger: noryx.continuousListening
                                enabledButton: !noryx.micMuted && noryx.micCapturing
                                onClicked: noryx.speakCommandNow()
                            }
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
                            NoryxButton {
                                objectName: "cancelTaskBtn"
                                visible: noryx.activeTaskCancelable
                                text: "Cancel Task"
                                danger: true
                                onClicked: noryx.cancelCurrentTask()
                            }
                            NoryxButton {
                                text: "Quit NORYX"
                                danger: true
                                onClicked: noryx.requestShutdown()
                            }
                        }

                        // On-Screen Local File Upload Confirmation Card (Voice Alone Never Authorizes Transfers)
                        Rectangle {
                            id: uploadConfirmCard
                            objectName: "uploadConfirmCard"
                            visible: noryx.hasStagedUpload
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: uploadConfirmCol.implicitHeight + 22
                            color: "#111722"
                            border.width: 1
                            border.color: "#E59A24"
                            radius: 4

                            ColumnLayout {
                                id: uploadConfirmCol
                                anchors.fill: parent
                                anchors.margins: 11
                                spacing: 7

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "CONFIRM LOCAL AI FILE UPLOAD (EXPLICIT ON-SCREEN APPROVAL REQUIRED)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: noryx.stagedUpload.offline_verified ? "OFFLINE LOOPBACK VERIFIED" : "UNVERIFIED"
                                        color: noryx.stagedUpload.offline_verified ? "#75C694" : "#DF7D6C"
                                        font.family: "Consolas"
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                    }
                                }

                                GridLayout {
                                    Layout.fillWidth: true
                                    columns: 2
                                    columnSpacing: 14
                                    rowSpacing: 4

                                    Text { text: "Document Name:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.document_name; color: "#F4F7FB"; font.family: "Segoe UI"; font.pixelSize: 12; font.weight: Font.DemiBold; Layout.fillWidth: true }

                                    Text { text: "Complete Local Path:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.full_path; color: "#D5DFED"; font.family: "Consolas"; font.pixelSize: 11; elide: Text.ElideMiddle; Layout.fillWidth: true }

                                    Text { text: "File Size:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.size_label + " (" + noryx.stagedUpload.size_bytes + " bytes · SHA-256 " + noryx.stagedUpload.sha256_prefix + ")"; color: "#D5DFED"; font.family: "Consolas"; font.pixelSize: 11; Layout.fillWidth: true }

                                    Text { text: "File Type:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.file_type; color: "#D5DFED"; font.family: "Segoe UI"; font.pixelSize: 12; Layout.fillWidth: true }

                                    Text { text: "Destination Application:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.destination_name + " (" + noryx.stagedUpload.mode + ")"; color: "#75C694"; font.family: "Segoe UI"; font.pixelSize: 12; font.weight: Font.DemiBold; Layout.fillWidth: true }

                                    Text { text: "Exact Local Address:"; color: "#8E99AA"; font.family: "Consolas"; font.pixelSize: 11 }
                                    Text { text: noryx.stagedUpload.destination_url; color: "#75C694"; font.family: "Consolas"; font.pixelSize: 11; Layout.fillWidth: true }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 4
                                    spacing: 10
                                    NoryxButton {
                                        objectName: "confirmUploadBtn"
                                        text: "Confirm Local Upload"
                                        primary: true
                                        implicitHeight: 28
                                        onClicked: noryx.confirmStagedUpload()
                                    }
                                    NoryxButton {
                                        objectName: "cancelUploadBtn"
                                        text: "Cancel Upload"
                                        danger: true
                                        implicitHeight: 28
                                        onClicked: noryx.cancelStagedUpload()
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: "External transfers & voice-only bypass are blocked by PolicyEngine"
                                        color: "#6C7788"
                                        font.family: "Segoe UI"
                                        font.pixelSize: 11
                                    }
                                }
                            }
                        }

                        // Ambiguous File Selection Prompt (Never guesses between similar filenames)
                        Rectangle {
                            visible: noryx.pendingChoices.length > 0
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: disambigCol.implicitHeight + 20
                            color: "#111620"
                            border.width: 1
                            border.color: "#7A5216"
                            radius: 4

                            ColumnLayout {
                                id: disambigCol
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 8

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "SELECT MATCHING FILE OR FOLDER (SAY 'OPTION <N>' OR CLICK OPEN)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    NoryxButton {
                                        text: "Cancel"
                                        danger: true
                                        implicitHeight: 24
                                        onClicked: noryx.cancelCurrentTask()
                                    }
                                }

                                Repeater {
                                    model: noryx.pendingChoices
                                    delegate: RowLayout {
                                        required property var modelData
                                        Layout.fillWidth: true
                                        spacing: 10
                                        Text {
                                            text: "Option " + modelData.index + ": " + modelData.name
                                            color: "#EEF3FA"
                                            font.family: "Segoe UI"
                                            font.pixelSize: 12
                                            font.weight: Font.DemiBold
                                        }
                                        Text {
                                            text: modelData.full_path + " · " + modelData.modified_label
                                            color: "#7B8799"
                                            font.family: "Consolas"
                                            font.pixelSize: 10
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        NoryxButton {
                                            text: modelData.is_dir ? "Open Folder" : "Open File"
                                            primary: true
                                            implicitHeight: 24
                                            onClicked: noryx.openPendingChoice(modelData.index)
                                        }
                                    }
                                }
                            }
                        }

                        // Offline Email Draft Review Card (Clipboard-Only — Local-Only Boundary)
                        Rectangle {
                            visible: noryx.emailDraftText !== ""
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: draftCol.implicitHeight + 20
                            color: "#0C1016"
                            border.width: 1
                            border.color: "#222C3D"
                            radius: 4

                            ColumnLayout {
                                id: draftCol
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 8

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "OFFLINE EMAIL DRAFT (LOCAL REVIEW ONLY — SENDING DISABLED)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    NoryxButton {
                                        text: "Copy Draft"
                                        primary: true
                                        implicitHeight: 24
                                        onClicked: noryx.copyEmailDraft()
                                    }
                                    NoryxButton {
                                        text: "Clear"
                                        implicitHeight: 24
                                        onClicked: noryx.clearEmailDraft()
                                    }
                                }
                                Text {
                                    text: noryx.emailDraftText
                                    color: "#D5DFED"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }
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
                                       + " · " + (noryx.asrLoaded ? "Whisper ASR Ready" : "ASR On-Demand")
                                       + " · " + (noryx.llmLoaded ? ("Qwen3 (" + noryx.llmMemMb.toFixed(0) + " MB)") : "Qwen3 On-Demand")
                                       + " · " + noryx.loadedTtsLabel
                                valueColor: "#B4BECC"
                                note: "Deterministic commands skip Qwen3; only one TTS backend and optional Qwen3 load within the 3 GB reserve"
                            }
                            MetricRow {
                                label: "Latest Transcript & Final Response"
                                value: noryx.lastAnswerText !== "" ? noryx.lastAnswerText : (noryx.lastTranscript !== "" ? ("\"" + noryx.lastTranscript + "\"") : "None yet")
                                valueColor: noryx.lastAnswerText !== "" ? "#75C694" : (noryx.lastTranscript !== "" ? "#F5B84B" : "#8F9BAD")
                                note: "Route: " + noryx.lastRouteLabel + " | Transcript: " + (noryx.lastTranscript !== "" ? noryx.lastTranscript : "None")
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

                        // Voice Interaction Modes & Floating HUD Scale (NORYX 2.0)
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: modeCol.implicitHeight + 20
                            color: "#0C1017"
                            border.width: 1
                            border.color: "#1E2634"
                            radius: 3

                            ColumnLayout {
                                id: modeCol
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 8

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "VOICE INTERACTION MODE & FLOATING HUD SIZE"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: noryx.interactionModeLabel + "  ·  HUD " + Math.round(noryx.hudScale * 100) + "%"
                                        color: "#75C694"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    NoryxButton {
                                        text: "Mode A: Always-Wake"
                                        primary: noryx.interactionMode === "always_wake"
                                        onClicked: noryx.setInteractionMode("always_wake")
                                    }
                                    NoryxButton {
                                        text: "Mode B: Persistent Listen"
                                        primary: noryx.interactionMode === "persistent_session"
                                        onClicked: noryx.setInteractionMode("persistent_session")
                                    }
                                    NoryxButton {
                                        text: "Mode C: Push-to-Talk"
                                        primary: noryx.interactionMode === "push_to_talk"
                                        onClicked: noryx.setInteractionMode("push_to_talk")
                                    }
                                    NoryxButton {
                                        text: "HUD 50%"
                                        primary: noryx.hudScale <= 0.55
                                        onClicked: noryx.setHudScale(0.50)
                                    }
                                    NoryxButton {
                                        text: "HUD 65% (Default)"
                                        primary: noryx.hudScale > 0.55 && noryx.hudScale <= 0.72
                                        onClicked: noryx.setHudScale(0.65)
                                    }
                                    NoryxButton {
                                        text: "HUD 80%"
                                        primary: noryx.hudScale > 0.72 && noryx.hudScale <= 0.90
                                        onClicked: noryx.setHudScale(0.80)
                                    }
                                    NoryxButton {
                                        text: "HUD 100%"
                                        primary: noryx.hudScale > 0.90
                                        onClicked: noryx.setHudScale(1.0)
                                    }
                                }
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
                                label: "Voice Settings & Active Speech Output"
                                value: noryx.selectedVoiceLabel
                                valueColor: "#F5B84B"
                                note: noryx.voiceOptions.length + " evaluated voices verified locally · State: " + noryx.ttsPlaybackState.toUpperCase()
                                showSeparator: false
                            }
                        }

                        // Dedicated Voice Settings & Complete LLM-to-Speech Controls
                        Rectangle {
                            id: voiceSettingsCard
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: voiceSettingsCol.implicitHeight + 24
                            color: "#0C1016"
                            border.width: 1
                            border.color: noryx.isSpeaking ? "#C6831E" : "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: voiceSettingsCol
                                anchors.fill: parent
                                anchors.margins: 12
                                spacing: 10

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "VOICE SETTINGS (SELECTABLE MALE VOICES & SPEECH CONTROLS)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: noryx.ttsPlaybackState === "speaking"
                                              ? "SPEAKING LIVE"
                                              : (noryx.ttsPlaybackState === "paused" ? "PAUSED" : "READY")
                                        color: noryx.ttsPlaybackState === "speaking" ? "#F5B84B" : (noryx.ttsPlaybackState === "paused" ? "#DF9A4B" : "#75C694")
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                }

                                // Voice Selection Dropdown + Play Sample Button
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 10

                                    ComboBox {
                                        id: voiceCombo
                                        objectName: "voiceSelectorCombo"
                                        Layout.fillWidth: true
                                        implicitHeight: 34
                                        model: noryx.voiceOptions
                                        textRole: "display_name"
                                        currentIndex: noryx.selectedVoiceIndex
                                        onActivated: function(idx) { noryx.selectVoiceIndex(idx) }

                                        background: Rectangle {
                                            color: "#090D14"
                                            border.width: 1
                                            border.color: voiceCombo.activeFocus ? "#C6831E" : "#253042"
                                            radius: 3
                                        }
                                        contentItem: Text {
                                            leftPadding: 10
                                            rightPadding: 28
                                            text: voiceCombo.displayText
                                            color: "#EEF3FA"
                                            font.family: "Segoe UI"
                                            font.pixelSize: 12
                                            verticalAlignment: Text.AlignVCenter
                                            elide: Text.ElideRight
                                        }
                                        delegate: ItemDelegate {
                                            width: voiceCombo.width
                                            height: 32
                                            highlighted: voiceCombo.highlightedIndex === index
                                            background: Rectangle {
                                                color: highlighted ? "#1B2433" : "#0C1016"
                                            }
                                            contentItem: Text {
                                                text: modelData.display_name
                                                color: highlighted ? "#F5B84B" : "#DFE6F0"
                                                font.family: "Segoe UI"
                                                font.pixelSize: 12
                                                elide: Text.ElideRight
                                                verticalAlignment: Text.AlignVCenter
                                            }
                                        }
                                        popup: Popup {
                                            y: voiceCombo.height + 2
                                            width: voiceCombo.width
                                            implicitHeight: contentItem.implicitHeight + 4
                                            padding: 2
                                            contentItem: ListView {
                                                clip: true
                                                implicitHeight: Math.min(260, contentHeight)
                                                model: voiceCombo.popup.visible ? voiceCombo.delegateModel : null
                                                currentIndex: voiceCombo.highlightedIndex
                                            }
                                            background: Rectangle {
                                                color: "#0C1016"
                                                border.width: 1
                                                border.color: "#2C3A4F"
                                                radius: 3
                                            }
                                        }
                                    }

                                    NoryxButton {
                                        objectName: "playVoiceSampleBtn"
                                        text: "Play Sample"
                                        primary: true
                                        implicitHeight: 34
                                        enabledButton: noryx.voiceOptions.length > 0
                                        onClicked: noryx.playSelectedVoiceSample()
                                    }
                                }

                                Text {
                                    text: "Output: " + noryx.voiceEndpointSummary + "  |  Loaded TTS: " + noryx.loadedTtsLabel + (noryx.ttsTtfaMs > 0 ? (" (TTFA " + noryx.ttsTtfaMs.toFixed(0) + " ms · Total " + noryx.ttsTotalSynthMs.toFixed(0) + " ms)") : "")
                                    color: "#8E99AA"
                                    font.family: "Consolas"
                                    font.pixelSize: 10
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                // Playback & Policy Toggles Row
                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 8

                                    NoryxButton {
                                        objectName: "stopSpeakingBtn"
                                        text: "Stop Speaking"
                                        danger: true
                                        enabledButton: noryx.isSpeaking
                                        onClicked: noryx.stopSpeaking()
                                    }
                                    NoryxButton {
                                        objectName: "pauseSpeakingBtn"
                                        text: "Pause Speaking"
                                        enabledButton: noryx.ttsPlaybackState === "speaking"
                                        onClicked: noryx.pauseSpeaking()
                                    }
                                    NoryxButton {
                                        objectName: "resumeSpeakingBtn"
                                        text: "Resume Speaking"
                                        primary: noryx.ttsPlaybackState === "paused"
                                        enabledButton: noryx.ttsPlaybackState === "paused"
                                        onClicked: noryx.resumeSpeaking()
                                    }
                                    NoryxButton {
                                        objectName: "autoSpeakToggleBtn"
                                        text: noryx.autoSpeakEnabled ? "Auto-Speak: ON" : "Auto-Speak: OFF"
                                        primary: noryx.autoSpeakEnabled
                                        onClicked: noryx.setAutoSpeakEnabled(!noryx.autoSpeakEnabled)
                                    }
                                    NoryxButton {
                                        objectName: "clarityToggleBtn"
                                        text: noryx.clarityAudioEnabled ? "Clarity EQ: ON" : "Clarity EQ: OFF"
                                        onClicked: noryx.setClarityAudioEnabled(!noryx.clarityAudioEnabled)
                                    }
                                }

                                // Speech Speed & Output Volume Sliders
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 14

                                    Text {
                                        text: "Speed " + noryx.voiceSpeed.toFixed(2) + "x"
                                        color: "#B4BECC"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                    Slider {
                                        from: 0.75
                                        to: 1.35
                                        stepSize: 0.05
                                        value: noryx.voiceSpeed
                                        Layout.fillWidth: true
                                        onMoved: noryx.setVoiceSpeed(value)
                                    }
                                    Text {
                                        text: "Volume " + Math.round(noryx.voiceVolume * 100) + "%"
                                        color: "#B4BECC"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                    Slider {
                                        from: 0.10
                                        to: 1.00
                                        stepSize: 0.05
                                        value: noryx.voiceVolume
                                        Layout.fillWidth: true
                                        onMoved: noryx.setVoiceVolume(value)
                                    }
                                }

                                Rectangle { Layout.fillWidth: true; height: 1; color: "#1B2330" }

                                // Local Question / Command Runner & Spoken Final Answer Display
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8

                                    TextField {
                                        id: localAskInput
                                        objectName: "localPromptInput"
                                        Accessible.role: Accessible.EditableText
                                        Accessible.name: "Local prompt input"
                                        Layout.fillWidth: true
                                        implicitHeight: 32
                                        placeholderText: "Ask locally (e.g. 'Explain what an API is.' or 'Open Calculator')"
                                        color: "#EDF2FA"
                                        placeholderTextColor: "#5E6B7E"
                                        font.family: "Segoe UI"
                                        font.pixelSize: 12
                                        background: Rectangle {
                                            color: "#090D14"
                                            border.width: 1
                                            border.color: localAskInput.activeFocus ? "#C6831E" : "#222C3D"
                                            radius: 3
                                        }
                                        onAccepted: {
                                            if (text.trim() !== "") {
                                                noryx.submitLocalRequest(text)
                                            }
                                        }
                                    }
                                    NoryxButton {
                                        text: "Ask / Run Locally"
                                        primary: true
                                        implicitHeight: 32
                                        enabledButton: localAskInput.text.trim() !== ""
                                        onClicked: noryx.submitLocalRequest(localAskInput.text)
                                    }
                                    NoryxButton {
                                        text: "Unload Qwen3"
                                        enabledButton: noryx.llmLoaded
                                        implicitHeight: 32
                                        onClicked: noryx.unloadLlmModel()
                                    }
                                }

                                Rectangle {
                                    visible: noryx.lastAnswerText !== "" || noryx.llmStatusText !== ""
                                    Layout.fillWidth: true
                                    implicitHeight: ansCol.implicitHeight + 14
                                    color: "#090C11"
                                    border.width: 1
                                    border.color: "#1B2534"
                                    radius: 3

                                    ColumnLayout {
                                        id: ansCol
                                        anchors.fill: parent
                                        anchors.margins: 7
                                        spacing: 3
                                        Text {
                                            text: "Route: " + noryx.lastRouteLabel + "  |  Qwen3: " + noryx.llmStatusText + (noryx.llmMemMb > 0 ? (" (" + noryx.llmMemMb.toFixed(0) + " MB)") : "")
                                            color: "#8E99AA"
                                            font.family: "Consolas"
                                            font.pixelSize: 10
                                            wrapMode: Text.WordWrap
                                            Layout.fillWidth: true
                                        }
                                        Text {
                                            objectName: "lastAnswerOutput"
                                            Accessible.role: Accessible.StaticText
                                            Accessible.name: text
                                            text: noryx.lastAnswerText !== "" ? noryx.lastAnswerText : "No local response generated yet."
                                            color: "#E8EFF8"
                                            font.family: "Segoe UI"
                                            font.pixelSize: 12
                                            wrapMode: Text.WordWrap
                                            Layout.fillWidth: true
                                        }
                                    }
                                }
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
                                }
                            }
                        }

                        // Phase 7 Neural TTS Voice Audition Panel (Local WAVs — User Click Playback Only)
                        Rectangle {
                            id: auditionCard
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: auditionCol.implicitHeight + 24
                            color: "#0C1016"
                            border.width: 1
                            border.color: noryx.auditionPlaying ? "#C6831E" : "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: auditionCol
                                anchors.fill: parent
                                anchors.margins: 12
                                spacing: 10

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: "MALE VOICE AUDITION — CLARITY A/B & CANDIDATE COMPARISON"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: noryx.auditionPlaying
                                              ? "SPEAKING (KWS SUSPENDED)"
                                              : (noryx.auditionClarityEnabled ? "CLARITY CHAIN ON (-1.0 dBTP)" : "RAW ENGINE OUTPUT")
                                        color: noryx.auditionPlaying ? "#F5B84B" : (noryx.auditionClarityEnabled ? "#75C694" : "#B4BECC")
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                }

                                // WASAPI Playback Chain Status & Instant Raw vs Clarity A/B Controls
                                Rectangle {
                                    Layout.fillWidth: true
                                    implicitHeight: dspBar.implicitHeight + 14
                                    color: "#090D13"
                                    border.width: 1
                                    border.color: "#1B2534"
                                    radius: 3

                                    ColumnLayout {
                                        id: dspBar
                                        anchors.fill: parent
                                        anchors.margins: 7
                                        spacing: 6

                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 8
                                            Text {
                                                text: "WASAPI Render: " + noryx.auditionEndpointSummary
                                                color: "#75C694"
                                                font.family: "Consolas"
                                                font.pixelSize: 11
                                                elide: Text.ElideRight
                                                Layout.fillWidth: true
                                            }
                                            NoryxButton {
                                                text: noryx.auditionClarityEnabled ? "Mode: Clarity (Click for Raw)" : "Mode: Raw (Click for Clarity)"
                                                primary: noryx.auditionClarityEnabled
                                                onClicked: noryx.setAuditionClarityEnabled(!noryx.auditionClarityEnabled)
                                            }
                                            NoryxButton {
                                                text: "Refresh Output"
                                                onClicked: noryx.reloadAuditionCatalog()
                                            }
                                        }

                                        Text {
                                            text: noryx.auditionClarityEnabled
                                                  ? "Clarity Chain: 105 Hz HPF + -3 dB @ 175 Hz low-shelf + +3.5 dB @ 2.9 kHz presence -> -15.5 dBFS active loudness (-1.0 dBTP soft ceiling) -> 2x sinc 48 kHz stereo WASAPI."
                                                  : "Raw Chain: Unprocessed engine 24 kHz PCM (0 EQ, 0 gain change) -> 2x windowed-sinc 48 kHz stereo WASAPI for direct A/B comparison."
                                            color: "#8E99AA"
                                            font.family: "Segoe UI"
                                            font.pixelSize: 11
                                            wrapMode: Text.WordWrap
                                            Layout.fillWidth: true
                                        }
                                    }
                                }

                                Text {
                                    text: noryx.auditionStatusText
                                    color: "#B4BECC"
                                    font.family: "Segoe UI"
                                    font.pixelSize: 12
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                // Candidate Voice Table
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 4
                                    Repeater {
                                        model: noryx.auditionVoices
                                        delegate: Rectangle {
                                            required property int index
                                            required property var modelData
                                            readonly property bool isSelected: ccWindow.selectedAuditionVoiceIdx === index
                                            Layout.fillWidth: true
                                            implicitHeight: voiceRow.implicitHeight + 12
                                            color: isSelected ? "#171D28" : "#090C11"
                                            border.width: 1
                                            border.color: isSelected ? "#C6831E" : "#1A222F"
                                            radius: 3

                                            RowLayout {
                                                id: voiceRow
                                                anchors.fill: parent
                                                anchors.margins: 6
                                                spacing: 10

                                                Rectangle {
                                                    width: 8
                                                    height: 8
                                                    radius: 4
                                                    color: isSelected ? "#F5B84B" : "#2B3648"
                                                }

                                                ColumnLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 2
                                                    Text {
                                                        text: modelData.display_name + "  [" + modelData.engine_label + "]  ·  F0 " + modelData.median_f0_hz.toFixed(0) + " Hz"
                                                        color: isSelected ? "#F5B84B" : "#E5EAF2"
                                                        font.family: "Segoe UI"
                                                        font.pixelSize: 12
                                                        font.weight: isSelected ? Font.DemiBold : Font.Normal
                                                    }
                                                    Text {
                                                        text: "Origin: " + modelData.origin + " | <150Hz " + modelData.raw_bass_150_pct.toFixed(1) + "%->" + modelData.clear_bass_150_pct.toFixed(1) + "% | 2-4kHz " + modelData.raw_presence_2k4k_pct.toFixed(1) + "%->" + modelData.clear_presence_2k4k_pct.toFixed(1) + "% | " + modelData.license
                                                        color: "#8E99AA"
                                                        font.family: "Consolas"
                                                        font.pixelSize: 10
                                                        elide: Text.ElideRight
                                                        Layout.fillWidth: true
                                                    }
                                                }

                                                Text {
                                                    text: (noryx.auditionClarityEnabled ? modelData.clear_active_rms_dbfs.toFixed(1) : modelData.raw_active_rms_dbfs.toFixed(1)) + " dBFS | TTFA " + modelData.ttfa_display + " | RAM " + modelData.peak_ws_mb.toFixed(0) + " MB"
                                                    color: isSelected ? "#75C694" : "#B4BECC"
                                                    font.family: "Consolas"
                                                    font.pixelSize: 11
                                                }
                                            }

                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: ccWindow.selectedAuditionVoiceIdx = index
                                            }
                                        }
                                    }
                                }

                                // Test Sentences Selector (All 8 Section 5 Sentences)
                                Text {
                                    text: "CONVERSATIONAL TEST SENTENCES (24 kHz SYNTHESIS -> WASAPI 48 kHz STEREO OUTPUT)"
                                    color: "#8E99AA"
                                    font.family: "Consolas"
                                    font.pixelSize: 10
                                    font.weight: Font.Bold
                                }

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 3
                                    Repeater {
                                        model: noryx.auditionSentences
                                        delegate: Rectangle {
                                            required property int index
                                            required property var modelData
                                            readonly property bool isSelected: ccWindow.selectedAuditionSentenceIdx === index
                                            Layout.fillWidth: true
                                            implicitHeight: sentTxt.implicitHeight + 10
                                            color: isSelected ? "#151B25" : "#0A0D12"
                                            border.width: 1
                                            border.color: isSelected ? "#C6831E" : "#18202C"
                                            radius: 3

                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.margins: 5
                                                spacing: 8
                                                Text {
                                                    text: (index + 1) + "."
                                                    color: isSelected ? "#F5B84B" : "#6F7B8F"
                                                    font.family: "Consolas"
                                                    font.pixelSize: 11
                                                }
                                                Text {
                                                    id: sentTxt
                                                    text: "\"" + modelData.text + "\""
                                                    color: isSelected ? "#F4F7FB" : "#B4BECC"
                                                    font.family: "Segoe UI"
                                                    font.pixelSize: 12
                                                    wrapMode: Text.WordWrap
                                                    Layout.fillWidth: true
                                                }
                                            }

                                            MouseArea {
                                                anchors.fill: parent
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: ccWindow.selectedAuditionSentenceIdx = index
                                            }
                                        }
                                    }
                                }

                                // Explicit Playback & Volume Controls
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 10
                                    NoryxButton {
                                        text: "Play Selected Sentence"
                                        primary: true
                                        enabledButton: noryx.auditionAvailable && noryx.auditionVoices.length > 0 && noryx.auditionSentences.length > 0
                                        onClicked: {
                                            var v = noryx.auditionVoices[Math.min(ccWindow.selectedAuditionVoiceIdx, noryx.auditionVoices.length - 1)]
                                            var s = noryx.auditionSentences[Math.min(ccWindow.selectedAuditionSentenceIdx, noryx.auditionSentences.length - 1)]
                                            noryx.playAuditionSample(v.engine_id, v.voice_id, s.id)
                                        }
                                    }
                                    NoryxButton {
                                        text: "Play All 8 Sentences"
                                        enabledButton: noryx.auditionAvailable && noryx.auditionVoices.length > 0
                                        onClicked: {
                                            var v = noryx.auditionVoices[Math.min(ccWindow.selectedAuditionVoiceIdx, noryx.auditionVoices.length - 1)]
                                            noryx.playAuditionAll(v.engine_id, v.voice_id)
                                        }
                                    }
                                    NoryxButton {
                                        text: "Stop Playback"
                                        danger: true
                                        enabledButton: noryx.auditionPlaying
                                        onClicked: noryx.stopAudition()
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: "Vol " + Math.round(noryx.auditionVolume * 100) + "%"
                                        color: "#B4BECC"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                    }
                                    Slider {
                                        from: 0.2
                                        to: 1.0
                                        stepSize: 0.05
                                        value: noryx.auditionVolume
                                        Layout.preferredWidth: 110
                                        onMoved: noryx.setAuditionVolume(value)
                                    }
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
                            spacing: 10
                            Text {
                                text: "Validated local application registry (config/applications.json + user apps). Launching and UIA/Win32 window switching execute strictly without shell=True."
                                color: "#8E99AA"
                                font.pixelSize: 13
                                wrapMode: Text.WordWrap
                                Layout.fillWidth: true
                            }
                            NoryxButton {
                                text: "Scan Installed Apps"
                                primary: true
                                onClicked: noryx.scanDiscoveredApps()
                            }
                            NoryxButton {
                                text: "Rescan Registry"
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
                                        spacing: 10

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
                                            text: "Launch"
                                            primary: true
                                            enabledButton: modelData.available
                                            implicitHeight: 26
                                            onClicked: noryx.launchApplication(modelData.id)
                                        }

                                        NoryxButton {
                                            text: "Switch"
                                            enabledButton: modelData.available
                                            implicitHeight: 26
                                            onClicked: noryx.switchApplicationWindow(modelData.id)
                                        }

                                        NoryxButton {
                                            visible: Boolean(modelData.is_user_added)
                                            text: "Remove"
                                            danger: true
                                            implicitHeight: 26
                                            onClicked: noryx.removeRegisteredApp(modelData.id)
                                        }
                                    }

                                    Rectangle { Layout.fillWidth: true; height: 1; color: "#181F2A" }
                                }
                            }
                        }

                        // Discovered Start Menu / Registry Apps + Manual Custom Application Registration
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: addAppCol.implicitHeight + 22
                            color: "#0C1016"
                            border.width: 1
                            border.color: "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: addAppCol
                                anchors.fill: parent
                                anchors.margins: 11
                                spacing: 10

                                Text {
                                    text: "ADD EXPLICIT LOCAL APPLICATION (EXECUTABLE VALIDATED BY POLICY ENGINE)"
                                    color: "#F5B84B"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.weight: Font.Bold
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    TextField {
                                        id: newAppId
                                        Layout.preferredWidth: 110
                                        implicitHeight: 30
                                        placeholderText: "id (e.g. notepad)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAppName
                                        Layout.preferredWidth: 150
                                        implicitHeight: 30
                                        placeholderText: "Display Name"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAppPath
                                        Layout.fillWidth: true
                                        implicitHeight: 30
                                        placeholderText: "Full .exe path (e.g. C:\\Windows\\System32\\notepad.exe)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    NoryxButton {
                                        text: "Register App"
                                        primary: true
                                        implicitHeight: 30
                                        enabledButton: newAppId.text.trim() !== "" && newAppName.text.trim() !== "" && newAppPath.text.trim() !== ""
                                        onClicked: {
                                            noryx.addRegisteredApp(newAppId.text, newAppName.text, newAppPath.text, "uia")
                                            newAppId.text = ""
                                            newAppName.text = ""
                                            newAppPath.text = ""
                                        }
                                    }
                                }

                                ColumnLayout {
                                    visible: noryx.discoveredApps.length > 0
                                    Layout.fillWidth: true
                                    spacing: 4
                                    Text {
                                        text: "Discovered via Start Menu / Windows App Paths (" + noryx.discoveredApps.length + " found — top 8 shown):"
                                        color: "#8E99AA"
                                        font.family: "Consolas"
                                        font.pixelSize: 10
                                    }
                                    Repeater {
                                        model: noryx.discoveredApps.slice(0, 8)
                                        delegate: RowLayout {
                                            required property var modelData
                                            Layout.fillWidth: true
                                            spacing: 8
                                            Text {
                                                text: modelData.display_name + " (" + modelData.source + ")"
                                                color: "#DCE4EF"
                                                font.pixelSize: 11
                                                Layout.preferredWidth: 230
                                                elide: Text.ElideRight
                                            }
                                            Text {
                                                text: modelData.executable_path
                                                color: "#6C7788"
                                                font.family: "Consolas"
                                                font.pixelSize: 10
                                                Layout.fillWidth: true
                                                elide: Text.ElideMiddle
                                            }
                                            NoryxButton {
                                                text: "Register"
                                                implicitHeight: 22
                                                onClicked: noryx.addRegisteredApp(modelData.id, modelData.display_name, modelData.executable_path, "uia")
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Permitted Local Search Roots Card
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: rootsCol.implicitHeight + 22
                            color: "#0C1016"
                            border.width: 1
                            border.color: "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: rootsCol
                                anchors.fill: parent
                                anchors.margins: 11
                                spacing: 8

                                Text {
                                    text: "PERMITTED LOCAL FILE SEARCH ROOTS (READ-ONLY · NO BACKGROUND SCANNING)"
                                    color: "#F5B84B"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.weight: Font.Bold
                                }

                                Repeater {
                                    model: noryx.searchRoots
                                    delegate: RowLayout {
                                        required property string modelData
                                        Layout.fillWidth: true
                                        spacing: 8
                                        Text {
                                            text: modelData
                                            color: "#D5DFED"
                                            font.family: "Consolas"
                                            font.pixelSize: 11
                                            elide: Text.ElideMiddle
                                            Layout.fillWidth: true
                                        }
                                        NoryxButton {
                                            text: "Remove"
                                            implicitHeight: 22
                                            onClicked: noryx.removeSearchRoot(modelData)
                                        }
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    TextField {
                                        id: newRootInput
                                        Layout.fillWidth: true
                                        implicitHeight: 30
                                        placeholderText: "Add permitted project folder path..."
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    NoryxButton {
                                        text: "Add Folder Root"
                                        primary: true
                                        implicitHeight: 30
                                        enabledButton: newRootInput.text.trim() !== ""
                                        onClicked: {
                                            noryx.addSearchRoot(newRootInput.text)
                                            newRootInput.text = ""
                                        }
                                    }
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
                    property bool tabLoadedOnce: false
                    onVisibleChanged: if (visible) tabLoadedOnce = true
                    Loader {
                        width: localAiScroll.availableWidth
                        active: localAiScroll.tabLoadedOnce || ccWindow.currentSection === 3
                        sourceComponent: ColumnLayout {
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
                                note: "DNS resolution, explicit port matching, and default-deny Playwright context filter enforced"
                            }
                            MetricRow {
                                label: "Configured Local AI Destinations"
                                value: noryx.localAiDestinations.length + " registered (" + noryx.localAiDestinations.filter(function(d){ return d.enabled }).length + " enabled)"
                                valueColor: noryx.localAiDestinations.length > 0 ? "#75C694" : "#8F9BAD"
                                note: "Empty isolated browser context (zero Chrome user profile or saved cookies accessed)"
                            }
                            MetricRow {
                                label: "Remote AI Services (ChatGPT, Gemini, Claude)"
                                value: "PERMANENTLY DISABLED"
                                valueColor: "#DF7D6C"
                                note: "No remote AI service setting, external redirect, or remote API call is allowed"
                                showSeparator: false
                            }
                        }

                        // Last Verified Receipt Proof Banner
                        Rectangle {
                            visible: noryx.lastUploadReceipt !== ""
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            Layout.topMargin: 12
                            implicitHeight: receiptCol.implicitHeight + 18
                            color: "#0C1512"
                            border.width: 1
                            border.color: "#2C5E46"
                            radius: 4
                            ColumnLayout {
                                id: receiptCol
                                anchors.fill: parent
                                anchors.margins: 9
                                spacing: 4
                                Text {
                                    text: "LAST VERIFIED DESTINATION UPLOAD RECEIPT"
                                    color: "#75C694"
                                    font.family: "Consolas"
                                    font.pixelSize: 10
                                    font.weight: Font.Bold
                                }
                                Text {
                                    text: noryx.lastUploadReceipt
                                    color: "#EEF3FA"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    wrapMode: Text.WrapAnywhere
                                    Layout.fillWidth: true
                                }
                            }
                        }

                        // Blocked External Network Request Log
                        Rectangle {
                            visible: noryx.lastBlockedRequests.length > 0
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            Layout.topMargin: 10
                            implicitHeight: blockedCol.implicitHeight + 18
                            color: "#180D10"
                            border.width: 1
                            border.color: "#6B2E31"
                            radius: 4
                            ColumnLayout {
                                id: blockedCol
                                anchors.fill: parent
                                anchors.margins: 9
                                spacing: 4
                                Text {
                                    text: "DEFAULT-DENY NETWORK GUARD — BLOCKED EXTERNAL REQUESTS / REDIRECTS"
                                    color: "#DF7D6C"
                                    font.family: "Consolas"
                                    font.pixelSize: 10
                                    font.weight: Font.Bold
                                }
                                Repeater {
                                    model: noryx.lastBlockedRequests
                                    delegate: Text {
                                        required property string modelData
                                        text: "• " + modelData
                                        color: "#F0B6AE"
                                        font.family: "Consolas"
                                        font.pixelSize: 10
                                        wrapMode: Text.WrapAnywhere
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                        }

                        // Registered Local AI Destinations List
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            Layout.topMargin: 12
                            implicitHeight: destListCol.implicitHeight + 22
                            color: "#0C1016"
                            border.width: 1
                            border.color: "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: destListCol
                                anchors.fill: parent
                                anchors.margins: 11
                                spacing: 8

                                Text {
                                    text: "REGISTERED LOOPBACK AI DESTINATIONS"
                                    color: "#F5B84B"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.weight: Font.Bold
                                }

                                Text {
                                    visible: noryx.localAiDestinations.length === 0
                                    text: "No local AI destinations registered yet. Add a verified loopback application below (e.g. http://127.0.0.1:8765)."
                                    color: "#7B8799"
                                    font.family: "Segoe UI"
                                    font.pixelSize: 12
                                    wrapMode: Text.WordWrap
                                    Layout.fillWidth: true
                                }

                                Repeater {
                                    model: noryx.localAiDestinations
                                    delegate: Rectangle {
                                        required property var modelData
                                        Layout.fillWidth: true
                                        implicitHeight: itemRow.implicitHeight + 16
                                        color: "#090D14"
                                        border.width: 1
                                        border.color: modelData.enabled ? "#274137" : "#4E2B2E"
                                        radius: 3

                                        ColumnLayout {
                                            id: itemRow
                                            anchors.fill: parent
                                            anchors.margins: 8
                                            spacing: 5

                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                Text {
                                                    text: modelData.name + " [" + modelData.id + "]"
                                                    color: "#EEF3FA"
                                                    font.family: "Segoe UI"
                                                    font.pixelSize: 13
                                                    font.weight: Font.DemiBold
                                                }
                                                Text {
                                                    text: modelData.mode
                                                    color: "#8E99AA"
                                                    font.family: "Consolas"
                                                    font.pixelSize: 10
                                                }
                                                Item { Layout.fillWidth: true }
                                                Text {
                                                    text: modelData.status_label
                                                    color: modelData.enabled ? "#75C694" : "#DF7D6C"
                                                    font.family: "Consolas"
                                                    font.pixelSize: 10
                                                    font.weight: Font.Bold
                                                }
                                            }

                                            Text {
                                                text: "Loopback Target: " + modelData.upload_url
                                                color: "#B4C2D4"
                                                font.family: "Consolas"
                                                font.pixelSize: 11
                                                elide: Text.ElideMiddle
                                                Layout.fillWidth: true
                                            }

                                            Text {
                                                visible: modelData.quarantine_reason !== ""
                                                text: "Blocked / Quarantine Reason: " + modelData.quarantine_reason
                                                color: "#DF7D6C"
                                                font.family: "Segoe UI"
                                                font.pixelSize: 11
                                                wrapMode: Text.WordWrap
                                                Layout.fillWidth: true
                                            }

                                            RowLayout {
                                                Layout.fillWidth: true
                                                spacing: 8
                                                NoryxButton {
                                                    text: "Open AI"
                                                    primary: true
                                                    enabledButton: modelData.enabled
                                                    implicitHeight: 24
                                                    onClicked: noryx.openLocalAiApp(modelData.id)
                                                }
                                                NoryxButton {
                                                    text: "Verify Offline"
                                                    implicitHeight: 24
                                                    onClicked: noryx.probeLocalAiDestination(modelData.id)
                                                }
                                                NoryxButton {
                                                    text: modelData.enabled ? "Disable" : "Enable"
                                                    implicitHeight: 24
                                                    onClicked: noryx.toggleLocalAiDestination(modelData.id, !modelData.enabled)
                                                }
                                                NoryxButton {
                                                    text: "Remove"
                                                    danger: true
                                                    implicitHeight: 24
                                                    onClicked: noryx.removeLocalAiDestination(modelData.id)
                                                }
                                                Item { Layout.fillWidth: true }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Manual Loopback Destination Registration Form
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            Layout.topMargin: 12
                            Layout.bottomMargin: 24
                            implicitHeight: addAiCol.implicitHeight + 22
                            color: "#0C1016"
                            border.width: 1
                            border.color: "#1E2634"
                            radius: 4

                            ColumnLayout {
                                id: addAiCol
                                anchors.fill: parent
                                anchors.margins: 11
                                spacing: 8

                                Text {
                                    text: "REGISTER LOCAL AI APPLICATION (STRICT 127.0.0.1 / ::1 LOOPBACK + OFFLINE ATTESTATION)"
                                    color: "#F5B84B"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                    font.weight: Font.Bold
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    TextField {
                                        id: newAiId
                                        Layout.preferredWidth: 120
                                        implicitHeight: 30
                                        placeholderText: "id (e.g. local_ai)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAiName
                                        Layout.preferredWidth: 165
                                        implicitHeight: 30
                                        placeholderText: "Name (e.g. Local AI)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAiUrl
                                        Layout.fillWidth: true
                                        implicitHeight: 30
                                        placeholderText: "Loopback URL with port (e.g. http://127.0.0.1:8765)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Text {
                                        text: "Interface Mode:"
                                        color: "#8E99AA"
                                        font.family: "Segoe UI"
                                        font.pixelSize: 12
                                    }
                                    NoryxButton {
                                        text: "Browser DOM (Playwright)"
                                        primary: ccWindow.newAiMode === "playwright_dom"
                                        implicitHeight: 26
                                        onClicked: ccWindow.newAiMode = "playwright_dom"
                                    }
                                    NoryxButton {
                                        text: "Local HTTP API"
                                        primary: ccWindow.newAiMode === "local_api"
                                        implicitHeight: 26
                                        onClicked: ccWindow.newAiMode = "local_api"
                                    }
                                    TextField {
                                        id: newAiUploadPath
                                        Layout.preferredWidth: 115
                                        implicitHeight: 28
                                        text: "/upload"
                                        placeholderText: "/upload"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAiPermPaths
                                        Layout.fillWidth: true
                                        implicitHeight: 28
                                        text: "/, /upload, /api"
                                        placeholderText: "Permitted paths (e.g. /, /upload, /api)"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                }

                                RowLayout {
                                    visible: ccWindow.newAiMode === "playwright_dom"
                                    Layout.fillWidth: true
                                    spacing: 8
                                    TextField {
                                        id: newAiFileSel
                                        Layout.fillWidth: true
                                        implicitHeight: 28
                                        text: "input[type='file']"
                                        placeholderText: "File input CSS selector"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAiSubmitSel
                                        Layout.fillWidth: true
                                        implicitHeight: 28
                                        text: "button[type='submit'], button#upload-btn"
                                        placeholderText: "Submit button selector"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                    TextField {
                                        id: newAiConfirmSel
                                        Layout.preferredWidth: 165
                                        implicitHeight: 28
                                        text: "#upload-status"
                                        placeholderText: "Confirm status selector"
                                        color: "#EEF3FA"
                                        placeholderTextColor: "#5E6B7E"
                                        background: Rectangle { color: "#090D14"; border.width: 1; border.color: "#222C3D"; radius: 3 }
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    Text {
                                        text: "Starts UNVERIFIED & DISABLED — live socket, process, redirect & plugin audit runs automatically against 127.0.0.1."
                                        color: "#8E99AA"
                                        font.family: "Segoe UI"
                                        font.pixelSize: 11
                                        wrapMode: Text.WordWrap
                                        Layout.fillWidth: true
                                    }
                                    NoryxButton {
                                        text: "Register & Verify"
                                        primary: true
                                        implicitHeight: 28
                                        enabledButton: newAiId.text.trim() !== "" && newAiName.text.trim() !== "" && newAiUrl.text.trim() !== ""
                                        onClicked: {
                                            noryx.addLocalAiDestination(
                                                newAiId.text,
                                                newAiName.text,
                                                newAiUrl.text,
                                                ccWindow.newAiMode,
                                                newAiUploadPath.text,
                                                newAiFileSel.text,
                                                newAiSubmitSel.text,
                                                newAiConfirmSel.text,
                                                false,
                                                false,
                                                false,
                                                newAiPermPaths.text
                                            )
                                            newAiId.text = ""
                                            newAiName.text = ""
                                            newAiUrl.text = ""
                                        }
                                    }
                                }
                            }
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

                            RowLayout {
                                Layout.fillWidth: true
                                Layout.bottomMargin: 6
                                Text {
                                    text: "WINDOWS DEFENDER FIREWALL & NETWORK ISOLATION AUDIT"
                                    color: "#F5B84B"
                                    font.family: "Consolas"
                                    font.pixelSize: 11
                                }
                                Item { Layout.fillWidth: true }
                                NoryxButton {
                                    text: "Re-verify Firewall State"
                                    implicitHeight: 24
                                    onClicked: noryx.refreshFirewallAudit()
                                }
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow {
                                label: "Software Architecture"
                                value: "LOCAL-ONLY BY DESIGN (ZERO TELEMETRY / CLOUD APIS)"
                                valueColor: "#75C694"
                                note: "Distinct from OS firewall enforcement; never blocks python.exe globally"
                            }
                            MetricRow {
                                label: "OS Firewall Isolation"
                                value: noryx.firewallStatusLabel
                                valueColor: noryx.firewallEnforced ? "#75C694" : "#F5B84B"
                                note: noryx.firewallDetail
                            }
                            MetricRow {
                                label: "Hardening & Rollback Procedures"
                                value: "scripts/enable_network_lockdown.ps1 | rollback_network_lockdown.ps1"
                                valueColor: "#B4C2D4"
                                note: "Explicit admin-only scripts scoping NORYX packaged .exe while keeping 127.0.0.1 loopback intact"
                                showSeparator: false
                            }
                        }

                        // Public External Browser Research Toggle (NORYX 2.0 Explicit Read-Only Web Gate)
                        Rectangle {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            implicitHeight: browserPermRow.implicitHeight + 18
                            color: "#0C1017"
                            border.width: 1
                            border.color: noryx.externalBrowserResearch ? "#3E6B4F" : "#4A3A24"
                            radius: 3

                            RowLayout {
                                id: browserPermRow
                                anchors.fill: parent
                                anchors.margins: 10
                                spacing: 12

                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 3
                                    Text {
                                        text: "PUBLIC BROWSER RESEARCH (READ-ONLY ISOLATED NORYX PROFILE)"
                                        color: "#F5B84B"
                                        font.family: "Consolas"
                                        font.pixelSize: 11
                                        font.weight: Font.Bold
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: noryx.externalBrowserResearch
                                              ? "Enabled: NORYX can search public topics in an isolated browser profile and compare websites. Private files, emails, calls, passwords, and remote uploads remain strictly blocked."
                                              : "Disabled: Offline Local-Only Mode enforced — external websites and web searches are blocked."
                                        color: "#9AA5B8"
                                        font.pixelSize: 12
                                        wrapMode: Text.WordWrap
                                    }
                                }

                                NoryxButton {
                                    text: noryx.externalBrowserResearch ? "Public Research: ON" : "Public Research: OFF"
                                    primary: noryx.externalBrowserResearch
                                    onClicked: noryx.setExternalBrowserResearch(!noryx.externalBrowserResearch)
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
                                label: "OS Memory Policy Tier (Production Reserve 3.0 GB)"
                                value: noryx.memoryTierSummary
                                valueColor: noryx.safetyReserveOk ? "#75C694" : (noryx.adaptiveRamMode ? "#E5B567" : "#DF7D6C")
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 10
                                Text {
                                    text: "Adaptive Memory Mode (use Windows pagefile commit headroom when RAM < 3 GB)"
                                    color: "#AEB8C8"
                                    font.pixelSize: 12
                                    Layout.fillWidth: true
                                    wrapMode: Text.WordWrap
                                }
                                NoryxButton {
                                    text: noryx.adaptiveRamMode ? "Adaptive ON" : "Strict 3 GB Only"
                                    primary: noryx.adaptiveRamMode
                                    onClicked: noryx.setAdaptiveRamMode(!noryx.adaptiveRamMode)
                                }
                            }
                            MetricRow {
                                label: "Audio Ring Buffer (In-Memory)"
                                value: noryx.audioBufferKb.toFixed(1) + " KB fixed (" + noryx.audioBufferedSeconds.toFixed(2) + " s active)"
                                valueColor: noryx.micCapturing ? "#75C694" : "#8F9BAD"
                                note: "16 kHz mono float32 circular buffer; discarded immediately on mute"
                            }
                            MetricRow {
                                label: "Model Residency & Managed Processes"
                                value: (noryx.wakeLoaded ? "KWS: Loaded (INT8 · 1T)" : "KWS: Unloaded")
                                       + " · " + (noryx.asrLoaded ? "ASR: Whisper INT8" : "ASR: On-Demand")
                                       + " · " + (noryx.llmLoaded ? ("LLM: Qwen3 (" + noryx.llmMemMb.toFixed(0) + " MB)") : (noryx.llmStatusText.indexOf("missing") >= 0 ? "LLM: Missing" : "LLM: On-Demand Ready"))
                                       + " · " + (noryx.ttsMemMb > 0 ? (noryx.loadedTtsLabel + " (" + noryx.ttsMemMb.toFixed(0) + " MB)") : "TTS: On-Demand Ready")
                                valueColor: noryx.wakeLoaded ? "#F5B84B" : "#8F9BAD"
                                note: "Internal child runtimes (llama-server.exe, pocket-tts.exe, noryx-kokoro-worker.exe) use loopback / private stdio IPC only and auto-stop with NORYX."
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
                            MetricRow {
                                label: "LLM & Voice Synthesis (Qwen3 / TTS)"
                                value: (noryx.llmLoaded ? ("Qwen3 Loaded (" + noryx.llmMemMb.toFixed(0) + " MB)") : noryx.llmStatusText)
                                       + " | "
                                       + (noryx.ttsTtfaMs > 0 ? ("TTS TTFA " + noryx.ttsTtfaMs.toFixed(0) + " ms") : noryx.ttsStatusText)
                                valueColor: noryx.llmLoaded ? "#75C694" : "#F5B84B"
                                showSeparator: false
                            }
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
