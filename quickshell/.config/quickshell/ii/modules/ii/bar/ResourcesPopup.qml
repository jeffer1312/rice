import qs.modules.common
import qs.modules.common.widgets
import qs.services
import QtQuick
import QtQuick.Layouts

StyledPopup {
    id: root

    readonly property var machine: SysStats.machine
    readonly property string cause: machine?.cause ?? ""
    readonly property real cpuWork: machine ? machine.work : ResourceUsage.cpuUsage * 100
    readonly property real cpuWait: machine ? machine.wait : ResourceUsage.cpuWait * 100
    readonly property real memoryUsed: machine ? machine.memory.used : ResourceUsage.memoryUsed * 1024
    readonly property real diskMax: Math.max(20 * 1024 * 1024, ...SysStats.diskHistory)
    readonly property int visibleGroups: 7

    property string sortBy: "cpu"
    property string expandedId: ""

    readonly property var rows: {
        const sorted = [...SysStats.groups].sort((a, b) => b[root.sortBy] - a[root.sortBy]).slice(0, root.visibleGroups);
        if (sorted.length === 0) return [];
        const rest = metric => sorted.reduce((left, g) => left - g[metric], totals[metric]);
        return [...sorted, {
            id: "others", name: "Others and system", icon: "more_horiz", detail: "", openedBy: "", age: 0, count: 0, main: 0,
            cpu: Math.max(0, rest("cpu")), mem: Math.max(0, rest("mem")),
            swap: Math.max(0, rest("swap")), disk: Math.max(0, rest("disk")), rows: []
        }];
    }
    readonly property var totals: ({
        cpu: root.cpuWork,
        mem: root.memoryUsed,
        swap: root.machine?.memory.swapUsed ?? 0,
        disk: root.machine ? root.machine.read + root.machine.write : 0
    })

    onActiveChanged: SysStats.groupWatchers += active ? 1 : -1
    Component.onDestruction: if (active) SysStats.groupWatchers -= 1

    function fixed(value, digits) {
        return Number(value).toLocaleString(Qt.locale(), "f", digits);
    }
    function percent(value) {
        return fixed(value, value < 10 ? 1 : 0) + "%";
    }
    function gb(bytes) {
        return fixed(bytes / 1073741824, 1) + " GB";
    }
    function size(bytes) {
        if (bytes >= 1073741824) return gb(bytes);
        return bytes >= 1048576 ? Math.round(bytes / 1048576) + " MB" : "0";
    }
    function rate(bytes) {
        const mb = bytes / 1048576;
        return mb >= 0.05 ? fixed(mb, mb < 10 ? 1 : 0) + " MB/s" : "0";
    }
    function duration(seconds) {
        if (seconds < 60) return Math.round(seconds) + " s";
        if (seconds < 3600) return Math.round(seconds / 60) + " min";
        return Math.floor(seconds / 3600) + " h " + Math.round(seconds % 3600 / 60) + " min";
    }
    function buildPhase(build) {
        if (build.phase === "linking") return Translation.tr("putting the program together");
        if (build.phase === "analyzing") return Translation.tr("analyzing the code");
        return Translation.tr("generating code") + (build.percent !== null ? " " + build.percent + "%" : "");
    }
    function buildLeft(build) {
        if (build.left === null) return "";
        if (build.left < 0) return Translation.tr("taking longer than usual");
        return build.left < 60 ? Translation.tr("less than 1 min left") : Translation.tr("about %1 left").arg(duration(build.left));
    }
    function who(culprit) {
        if (!culprit) return "";
        return Translation.tr(culprit.name) + (culprit.detail ? " (" + culprit.detail + ")" : "");
    }
    function causeName(cause) {
        return ({
            memory: Translation.tr("Out of memory"),
            disk: Translation.tr("Disk"),
            heat: Translation.tr("Heat"),
            slow: Translation.tr("Processor slowed down"),
            cpu: Translation.tr("Processor")
        })[cause] ?? "";
    }
    function causeIcon(cause) {
        return ({ memory: "memory_alt", disk: "hard_drive", heat: "thermostat", slow: "speed", cpu: "memory" })[cause] ?? "check_circle";
    }

    readonly property string causeTitle: ({
        memory: Translation.tr("Memory ran out and the PC is waiting for swap"),
        disk: Translation.tr("The disk is holding the PC back, not the processor"),
        heat: Translation.tr("Heat is slowing the processor down"),
        slow: Translation.tr("The processor is full and running below its normal speed"),
        cpu: Translation.tr("The processor is at its limit")
    })[cause] ?? Translation.tr("Nothing is holding the PC back right now")

    readonly property string causeFacts: {
        if (!machine) return "";
        const facts = ({
            memory: Translation.tr("%1 coming back from swap.").arg(rate(machine.swapIn)),
            disk: Translation.tr("%1 working, %2 stopped waiting for the disk.").arg(percent(cpuWork)).arg(percent(cpuWait)),
            heat: Translation.tr("%1 °C, running at %2 of %3 GHz.").arg(Math.round(machine.cpuTemp)).arg(fixed(machine.ghz, 1)).arg(fixed(machine.maxGhz, 1)),
            slow: Translation.tr("%1 GHz, the normal is %2 GHz.").arg(fixed(machine.ghz, 1)).arg(fixed(machine.baseGhz, 1)),
            cpu: Translation.tr("%1 in use.").arg(percent(cpuWork))
        })[cause] ?? Translation.tr("%1 of the processor in use.").arg(percent(cpuWork));
        const culprit = who(machine.culprit);
        return culprit ? facts + " " + Translation.tr("Biggest user: %1").arg(culprit) : facts;
    }

    component Note: StyledText {
        property bool alert: false
        Layout.fillWidth: true
        elide: Text.ElideRight
        font.pixelSize: Appearance.font.pixelSize.smaller
        color: alert ? Appearance.colors.colError : Appearance.colors.colSubtext
    }

    component CardTitle: RowLayout {
        property string icon
        property string title
        spacing: 5
        MaterialSymbol {
            text: parent.icon
            iconSize: Appearance.font.pixelSize.large
            color: Appearance.colors.colOnSurfaceVariant
        }
        StyledText {
            text: parent.title
            font.weight: Font.DemiBold
            color: Appearance.colors.colOnSurfaceVariant
        }
    }

    component CardValue: StyledText {
        property bool alert: false
        font.pixelSize: Appearance.font.pixelSize.large
        font.weight: Font.DemiBold
        color: alert ? Appearance.colors.colError : Appearance.colors.colOnLayer1
    }

    component Card: Rectangle {
        default property alias content: cardColumn.data
        Layout.preferredWidth: 176
        Layout.fillHeight: true
        implicitHeight: cardColumn.implicitHeight + 24
        radius: Appearance.rounding.normal
        color: Appearance.colors.colLayer1

        ColumnLayout {
            id: cardColumn
            anchors {
                left: parent.left
                right: parent.right
                top: parent.top
                margins: 12
            }
            spacing: 3
        }
    }

    component History: Item {
        property list<real> values: []
        property list<real> valuesBehind: []
        property int points: values.length
        property bool alert: false
        Layout.fillWidth: true
        Layout.topMargin: 4
        Layout.bottomMargin: 2
        implicitHeight: 26
        clip: true

        Graph {
            anchors.fill: parent
            visible: parent.valuesBehind.length > 1
            values: parent.valuesBehind
            points: parent.points
            color: Appearance.colors.colError
            fillOpacity: 0.35
            alignment: Graph.Alignment.Right
        }
        Graph {
            anchors.fill: parent
            visible: parent.values.length > 1
            values: parent.values
            points: parent.points
            color: parent.alert ? Appearance.colors.colError : Appearance.colors.colPrimary
            fillOpacity: 0.25
            alignment: Graph.Alignment.Right
        }
    }

    component Cell: StyledText {
        property bool dim: false
        Layout.preferredWidth: 72
        horizontalAlignment: Text.AlignRight
        font.pixelSize: Appearance.font.pixelSize.smaller
        color: dim ? Appearance.colors.colSubtext : Appearance.colors.colOnLayer1
    }

    component HeaderCell: MouseArea {
        id: headerCell
        required property string metric
        required property string title
        Layout.preferredWidth: 72
        implicitHeight: 24
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.sortBy = metric

        StyledText {
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: headerCell.title + (root.sortBy === headerCell.metric ? " ↓" : "")
            font.pixelSize: Appearance.font.pixelSize.smaller
            font.weight: Font.DemiBold
            color: root.sortBy === headerCell.metric || headerCell.containsMouse ? Appearance.colors.colOnLayer1 : Appearance.colors.colSubtext
        }
    }

    component Cells: RowLayout {
        required property var values
        property bool dim: false
        spacing: 8
        Cell { dim: parent.dim; text: root.percent(parent.values.cpu) }
        Cell { dim: parent.dim; text: root.size(parent.values.mem) }
        Cell { dim: parent.dim; text: root.size(parent.values.swap) }
        Cell { dim: parent.dim; text: root.rate(parent.values.disk) }
    }

    component GroupRow: Rectangle {
        id: groupRow
        required property int index
        readonly property var modelData: root.rows[index] ?? ({ id: "", name: "", icon: "", detail: "", openedBy: "", age: 0, count: 0, main: 0, cpu: 0, mem: 0, swap: 0, disk: 0, rows: [] })
        readonly property bool expandable: modelData.rows.length > 0
        readonly property bool expanded: expandable && root.expandedId === modelData.id
        readonly property var build: root.machine?.builds?.find(b => "build:" + b.project === modelData.id) ?? null
        readonly property string countText: {
            if (modelData.main > 1 && modelData.icon === "smart_toy") return Translation.tr("%1 sessions").arg(modelData.main);
            return modelData.count > 1 ? Translation.tr("%1 processes").arg(modelData.count) : "";
        }

        Layout.fillWidth: true
        implicitHeight: groupColumn.implicitHeight
        radius: Appearance.rounding.verysmall
        color: expanded || (expandable && rowArea.containsMouse) ? Appearance.colors.colLayer1 : "transparent"

        MouseArea {
            id: rowArea
            anchors.fill: parent
            hoverEnabled: true
            enabled: groupRow.expandable
            cursorShape: Qt.PointingHandCursor
            onClicked: root.expandedId = groupRow.expanded ? "" : groupRow.modelData.id
        }

        ColumnLayout {
            id: groupColumn
            anchors {
                left: parent.left
                right: parent.right
                leftMargin: 8
                rightMargin: 8
            }
            spacing: 0

            RowLayout {
                Layout.preferredHeight: 26
                spacing: 8

                MaterialSymbol {
                    text: groupRow.modelData.icon
                    iconSize: Appearance.font.pixelSize.normal
                    color: Appearance.colors.colSubtext
                }
                StyledText {
                    Layout.maximumWidth: 300
                    elide: Text.ElideRight
                    text: Translation.tr(groupRow.modelData.name)
                    font.pixelSize: Appearance.font.pixelSize.smallie
                    color: Appearance.colors.colOnLayer1
                }
                Note {
                    text: groupRow.build
                        ? [groupRow.modelData.detail, root.buildPhase(groupRow.build), root.buildLeft(groupRow.build)].filter(part => part).join(" · ")
                        : groupRow.modelData.detail || groupRow.countText
                }
                Rectangle {
                    implicitWidth: 62
                    implicitHeight: 5
                    radius: 3
                    color: Appearance.colors.colSurfaceContainerHighest
                    Rectangle {
                        readonly property real biggest: Math.max(...root.rows.map(g => g[root.sortBy]))
                        width: biggest > 0 ? parent.width * groupRow.modelData[root.sortBy] / biggest : 0
                        height: parent.height
                        radius: parent.radius
                        color: Appearance.colors.colPrimary
                    }
                }
                Cells { values: groupRow.modelData }
            }

            Repeater {
                model: groupRow.expanded ? [...groupRow.modelData.rows].sort((a, b) => b[root.sortBy] - a[root.sortBy]).slice(0, 5) : []
                delegate: RowLayout {
                    id: processRow
                    required property var modelData
                    Layout.preferredHeight: 21
                    Layout.leftMargin: 25
                    spacing: 8

                    StyledText {
                        Layout.maximumWidth: 300
                        elide: Text.ElideRight
                        text: processRow.modelData.name || Translation.tr("Commands that already finished")
                        font.pixelSize: Appearance.font.pixelSize.smaller
                        color: Appearance.colors.colOnLayer1
                    }
                    Note {
                        text: [
                            processRow.modelData.detail,
                            processRow.modelData.count > 1 ? Translation.tr("%1 processes").arg(processRow.modelData.count) : ""
                        ].filter(part => part).join(" · ")
                    }
                    Cells { values: processRow.modelData; dim: true }
                }
            }

            Note {
                visible: groupRow.expanded && groupRow.build !== null
                Layout.leftMargin: 25
                text: groupRow.build ? [
                    Translation.tr("Compiling %1 for %2").arg(groupRow.build.crate).arg(root.duration(groupRow.build.stepElapsed)),
                    groupRow.build.others > 0 ? Translation.tr("%1 more at the same time").arg(groupRow.build.others) : "",
                    groupRow.build.left === null ? Translation.tr("the time left appears after one complete build") : ""
                ].filter(part => part).join(" · ") : ""
            }

            Note {
                visible: groupRow.expanded
                Layout.leftMargin: 25
                Layout.bottomMargin: 6
                text: (groupRow.modelData.openedBy ? Translation.tr("Opened by %1").arg(groupRow.modelData.openedBy) + " · " : "")
                    + Translation.tr("running for %1").arg(root.duration(groupRow.modelData.age))
            }
        }
    }

    ColumnLayout {
        anchors.centerIn: parent
        spacing: 10

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: verdictRow.implicitHeight + 20
            radius: Appearance.rounding.small
            color: Appearance.colors.colLayer1

            RowLayout {
                id: verdictRow
                anchors {
                    left: parent.left
                    right: parent.right
                    verticalCenter: parent.verticalCenter
                    margins: 12
                }
                spacing: 10

                MaterialSymbol {
                    text: root.causeIcon(root.cause)
                    iconSize: Appearance.font.pixelSize.huge
                    color: root.cause ? Appearance.colors.colError : Appearance.colors.colOnSurfaceVariant
                }
                ColumnLayout {
                    spacing: 0
                    StyledText {
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        text: root.causeTitle
                        font.weight: Font.DemiBold
                        color: Appearance.colors.colOnLayer1
                    }
                    Note { text: root.causeFacts }
                }
                MouseArea {
                    implicitWidth: pinRow.implicitWidth
                    implicitHeight: 28
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.pinned = !root.pinned

                    RowLayout {
                        id: pinRow
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 4
                        MaterialSymbol {
                            text: root.pinned ? "close" : "keep"
                            iconSize: Appearance.font.pixelSize.normal
                            color: Appearance.colors.colSubtext
                        }
                        Note { text: root.pinned ? Translation.tr("Close") : Translation.tr("Click the bar to pin") }
                    }
                }
            }
        }

        RowLayout {
            spacing: 10

            Card {
                CardTitle { icon: "memory"; title: "CPU" }
                CardValue {
                    text: root.percent(root.cpuWork)
                    alert: root.cpuWork >= Config.options.bar.resources.cpuWarningThreshold
                }
                Note {
                    text: Translation.tr("+ %1 waiting for the disk").arg(root.percent(root.cpuWait))
                    alert: root.cpuWait >= 20
                }
                History {
                    values: ResourceUsage.cpuUsageHistory
                    valuesBehind: ResourceUsage.cpuUsageHistory.map((used, i) => Math.min(1, used + (ResourceUsage.cpuWaitHistory[i] ?? 0)))
                    points: ResourceUsage.historyLength
                }
                Row {
                    Layout.topMargin: 2
                    spacing: 3
                    Repeater {
                        model: ResourceUsage.cpuCoreUsage
                        delegate: Rectangle {
                            id: core
                            required property real modelData
                            required property int index
                            width: 9
                            height: 22
                            radius: 2
                            color: Appearance.colors.colSurfaceContainerHighest
                            Rectangle {
                                anchors.bottom: parent.bottom
                                width: parent.width
                                height: parent.height * Math.min(1, core.modelData + (ResourceUsage.cpuCoreWait[core.index] ?? 0))
                                radius: 2
                                color: Appearance.colors.colError
                                opacity: 0.55
                            }
                            Rectangle {
                                anchors.bottom: parent.bottom
                                width: parent.width
                                height: Math.max(2, parent.height * core.modelData)
                                radius: 2
                                color: Appearance.colors.colPrimary
                            }
                        }
                    }
                }
            }

            Card {
                readonly property bool nearLimit: root.machine ? root.machine.cpuTemp >= root.machine.cpuLimit - 10 && root.machine.cpuLimit > 0 : false
                id: tempCard
                CardTitle { icon: "thermostat"; title: Translation.tr("Temperature") }
                CardValue {
                    text: Math.round(root.machine?.cpuTemp || SystemTemp.temperature) + " °C"
                    alert: tempCard.nearLimit
                }
                Note { text: root.machine?.cpuLimit ? Translation.tr("the limit is %1 °C").arg(Math.round(root.machine.cpuLimit)) : "" }
                History {
                    values: SysStats.tempHistory
                    points: SysStats.historyLength
                    alert: tempCard.nearLimit
                }
                Note {
                    text: Translation.tr("%1 of %2 GHz").arg(root.fixed(root.machine?.ghz ?? 0, 1)).arg(root.fixed(root.machine?.maxGhz ?? 0, 1))
                }
                Note {
                    readonly property bool hot: root.cause === "heat" || (root.machine?.throttle ?? 0) >= 1
                    alert: hot || root.cause === "slow"
                    text: hot ? Translation.tr("slowed down by heat")
                        : alert ? Translation.tr("below the normal speed")
                        : Translation.tr("not slowed down by heat")
                }
                Note {
                    visible: (root.machine?.diskTemp ?? 0) > 0
                    alert: root.machine ? root.machine.diskLimit > 0 && root.machine.diskTemp >= root.machine.diskLimit - 10 : false
                    text: Translation.tr("SSD %1 °C of %2").arg(Math.round(root.machine?.diskTemp ?? 0)).arg(Math.round(root.machine?.diskLimit ?? 0))
                }
            }

            Card {
                CardTitle { icon: "memory_alt"; title: "RAM" }
                CardValue {
                    text: root.gb(root.memoryUsed)
                    alert: ResourceUsage.memoryUsedPercentage * 100 >= Config.options.bar.resources.memoryWarningThreshold
                }
                Note { text: Translation.tr("of %1").arg(root.gb(ResourceUsage.memoryTotal * 1024)) }
                History {
                    values: ResourceUsage.memoryUsageHistory
                    points: ResourceUsage.historyLength
                }
                Note {
                    visible: (root.machine?.memory.swapTotal ?? 0) > 0
                    alert: ResourceUsage.swapUsedPercentage * 100 >= Config.options.bar.resources.swapWarningThreshold
                    text: Translation.tr("Swap %1 of %2").arg(root.gb(root.totals.swap)).arg(root.gb(root.machine?.memory.swapTotal ?? 0))
                }
                Note {
                    readonly property real onDisk: root.machine?.memory.swapOnDisk ?? 0
                    visible: root.totals.swap > 0
                    alert: onDisk > 0
                    text: onDisk > 0 ? Translation.tr("%1 of it on the disk").arg(root.gb(onDisk)) : Translation.tr("all compressed in RAM")
                }
                Note {
                    visible: (root.machine?.memory.swapTotal ?? 0) > 0
                    readonly property real moving: (root.machine?.swapIn ?? 0) + (root.machine?.swapOut ?? 0)
                    alert: root.cause === "memory"
                    text: moving >= 52429 ? Translation.tr("moving %1 now").arg(root.rate(moving)) : Translation.tr("nothing moving now")
                }
            }

            Card {
                CardTitle { icon: "hard_drive"; title: Translation.tr("Disk") }
                CardValue {
                    text: root.rate(root.totals.disk)
                    alert: root.cause === "disk"
                }
                Note { text: Translation.tr("reads %1 · writes %2").arg(root.rate(root.machine?.read ?? 0)).arg(root.rate(root.machine?.write ?? 0)) }
                History {
                    values: SysStats.diskHistory.map(v => v / root.diskMax)
                    points: SysStats.historyLength
                    alert: root.cause === "disk"
                }
                Note {
                    alert: (root.machine?.busy ?? 0) >= 80
                    text: Translation.tr("busy %1 of the time").arg(root.percent(root.machine?.busy ?? 0))
                }
                Note {
                    alert: root.machine ? root.machine.diskFree < root.machine.diskTotal * 0.1 : false
                    text: Translation.tr("%1 free").arg(root.gb(root.machine?.diskFree ?? 0))
                }
            }

            Card {
                CardTitle { visible: ResourceUsage.gpuAvailable; icon: "developer_board"; title: "GPU" }
                CardValue {
                    visible: ResourceUsage.gpuAvailable
                    text: Math.round(ResourceUsage.gpuUsage * 100) + "%"
                    alert: ResourceUsage.gpuUsage * 100 >= Config.options.bar.resources.gpuWarningThreshold
                }
                Note {
                    visible: ResourceUsage.gpuAvailable
                    text: Math.round(ResourceUsage.gpuFreqMhz) + " MHz · " + root.fixed(ResourceUsage.gpuPowerW, 1) + " W"
                }
                CardTitle {
                    Layout.topMargin: ResourceUsage.gpuAvailable ? 10 : 0
                    icon: Network.materialSymbol
                    title: Translation.tr("Network")
                }
                Note { text: "↓ " + SysStats.formatSpeed(SysStats.netDown) }
                Note { text: "↑ " + SysStats.formatSpeed(SysStats.netUp) }
                Note {
                    text: Network.ethernet ? Translation.tr("Wired")
                        : (Network.networkName || Translation.tr("Disconnected"))
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0

            RowLayout {
                Layout.leftMargin: 8
                Layout.rightMargin: 8
                spacing: 8
                Note {
                    font.weight: Font.DemiBold
                    text: Translation.tr("Who is using it")
                }
                HeaderCell { metric: "cpu"; title: "CPU" }
                HeaderCell { metric: "mem"; title: "RAM" }
                HeaderCell { metric: "swap"; title: "Swap" }
                HeaderCell { metric: "disk"; title: Translation.tr("Disk") }
            }
            Note {
                visible: root.rows.length === 0
                Layout.leftMargin: 8
                text: Translation.tr("Measuring...")
            }
            Repeater {
                // By position, so an update refreshes the rows in place instead of rebuilding them.
                model: root.rows.length
                delegate: GroupRow {}
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            Layout.rightMargin: 8
            spacing: 3

            Note {
                font.weight: Font.DemiBold
                text: Translation.tr("Last slowdowns")
            }
            Note {
                visible: (root.machine?.events.length ?? 0) === 0
                text: Translation.tr("None since the bar started")
            }
            Repeater {
                model: root.machine?.events ?? []
                delegate: RowLayout {
                    id: eventRow
                    required property var modelData
                    spacing: 8
                    MaterialSymbol {
                        text: root.causeIcon(eventRow.modelData.cause)
                        iconSize: Appearance.font.pixelSize.normal
                        color: eventRow.modelData.end ? Appearance.colors.colSubtext : Appearance.colors.colError
                    }
                    StyledText {
                        text: Qt.formatTime(new Date(eventRow.modelData.start * 1000), "hh:mm")
                        font.pixelSize: Appearance.font.pixelSize.smaller
                        color: Appearance.colors.colOnLayer1
                    }
                    Note {
                        text: [
                            root.causeName(eventRow.modelData.cause),
                            eventRow.modelData.end ? root.duration(eventRow.modelData.end - eventRow.modelData.start) : Translation.tr("happening now"),
                            root.who(eventRow.modelData.culprit)
                        ].filter(part => part).join(" · ")
                    }
                }
            }
        }
    }
}
