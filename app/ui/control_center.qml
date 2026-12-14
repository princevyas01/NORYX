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
                        text: "PHASE 1 SHELL"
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
                                text: noryx.micMuted ? "Unmute Mic State" : "Mute Mic State"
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
                                label: "Microphone Capture"
                                value: "NOT ACTIVE (Phase 2)"
                                valueColor: "#8F9BAD"
                                note: "Hardware WASAPI stream attaches in Phase 2"
                            }
                            MetricRow {
                                label: "Wake-Word Monitor (\"Hey Noryx\")"
                                value: "NOT ACTIVE (Phase 3)"
                                valueColor: "#8F9BAD"
                                note: "Sherpa-ONNX 3.3M KWS attaches in Phase 3"
                            }
                            MetricRow {
                                label: "Owner Voice Profile"
                                value: "NOT ENROLLED (Phase 4)"
                                valueColor: "#8F9BAD"
                                note: "WeSpeaker DPAPI profile enrollment unlocks in Phase 4"
                            }
                            MetricRow {
                                label: "Local Speech & Language Models"
                                value: "UNLOADED (Phases 3-7)"
                                valueColor: "#8F9BAD"
                                note: "Zipformer ASR, Qwen3-0.6B, and Kokoro-82M are not loaded"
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
                            text: "Voice hardware, wake-word monitoring, speaker enrollment, and TTS synthesis are gated across Phases 2 through 7. Controls below show configured defaults and honest phase availability."
                            color: "#8E99AA"
                            font.pixelSize: 13
                            wrapMode: Text.WordWrap
                            Layout.fillWidth: true
                        }

                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0

                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow {
                                label: "Microphone Input Device"
                                value: "Unavailable (Phase 2)"
                                valueColor: "#8F9BAD"
                                note: "WASAPI device discovery and live RMS meter unlock in Phase 2"
                            }
                            MetricRow {
                                label: "Global Microphone Shortcut"
                                value: "Ctrl + Alt + M (Phase 2)"
                                valueColor: "#8F9BAD"
                                note: "Win32 RegisterHotKey registration unlocks in Phase 2"
                            }
                            MetricRow {
                                label: "Configured Wake Phrase"
                                value: noryx.wakePhrase
                                valueColor: "#F5B84B"
                                note: "Sherpa-ONNX GigaSpeech 3.3M KWS unlocks in Phase 3"
                            }
                            MetricRow {
                                label: "Owner Voice Verification"
                                value: "Not Configured (Phase 4)"
                                valueColor: "#8F9BAD"
                                note: "Requires 8-10 enrollment recordings; stored via Windows DPAPI"
                            }
                            MetricRow {
                                label: "Default Male TTS Voice"
                                value: "am_michael (Phase 7)"
                                valueColor: "#F5B84B"
                                note: "Available candidates in Phase 7: " + noryx.maleVoiceOptions.join(", ")
                                showSeparator: false
                            }
                        }

                        RowLayout {
                            Layout.leftMargin: 24
                            spacing: 10
                            NoryxButton { text: "Test Microphone (Phase 2)"; enabledButton: false }
                            NoryxButton { text: "Enroll Owner Voice (Phase 4)"; enabledButton: false }
                            NoryxButton { text: "Preview Male Voice (Phase 7)"; enabledButton: false }
                        }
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
                                label: "Model Residency"
                                value: "KWS: Unloaded · Speaker: Unloaded · ASR: Unloaded · LLM: Unloaded · TTS: Unloaded"
                                valueColor: "#8F9BAD"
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

                        // Pipeline Latency Placeholder (Honest)
                        ColumnLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: 24
                            Layout.rightMargin: 24
                            spacing: 0
                            Text {
                                text: "PIPELINE LATENCIES (PENDING PHASES 3-8)"
                                color: "#8793A4"
                                font.family: "Consolas"
                                font.pixelSize: 11
                                Layout.bottomMargin: 6
                            }
                            Rectangle { Layout.fillWidth: true; height: 1; color: "#1E2634" }
                            MetricRow { label: "Wake / Speaker / ASR / LLM / Action / TTS"; value: "Not measured (Phase 1)"; valueColor: "#8F9BAD"; showSeparator: false }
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
