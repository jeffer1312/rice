pragma Singleton
pragma ComponentBehavior: Bound

import qs.modules.common
import QtQuick
import Quickshell
import Quickshell.Io

/**
 * Simple polled resource usage service with RAM, Swap, and CPU usage.
 */
Singleton {
    id: root
	property real memoryTotal: 1
	property real memoryFree: 0
	property real memoryUsed: memoryTotal - memoryFree
    property real memoryUsedPercentage: memoryUsed / memoryTotal
    property real swapTotal: 1
	property real swapFree: 0
	property real swapUsed: swapTotal - swapFree
    property real swapUsedPercentage: swapTotal > 0 ? (swapUsed / swapTotal) : 0
    property real cpuUsage: 0
    property var previousCpuStats
    property real cpuWait: 0 // share of time idle only because the disk has not answered
    property list<real> cpuCoreUsage: []
    property list<real> cpuCoreWait: []
    property var previousCoreStats: []
    property bool gpuAvailable: false
    property real gpuUsage: 0
    property real gpuFreqMhz: 0
    property real gpuPowerW: 0

    property string maxAvailableMemoryString: kbToGbString(ResourceUsage.memoryTotal)
    property string maxAvailableSwapString: kbToGbString(ResourceUsage.swapTotal)
    property string maxAvailableCpuString: "--"

    readonly property int historyLength: Config?.options.resources.historyLength ?? 60
    property list<real> cpuUsageHistory: []
    property list<real> cpuWaitHistory: []
    property list<real> memoryUsageHistory: []
    property list<real> swapUsageHistory: []
    property list<real> gpuUsageHistory: []

    function kbToGbString(kb) {
        return (kb / (1024 * 1024)).toFixed(1) + " GB";
    }

    function updateMemoryUsageHistory() {
        memoryUsageHistory = [...memoryUsageHistory, memoryUsedPercentage]
        if (memoryUsageHistory.length > historyLength) {
            memoryUsageHistory.shift()
        }
    }
    function updateSwapUsageHistory() {
        swapUsageHistory = [...swapUsageHistory, swapUsedPercentage]
        if (swapUsageHistory.length > historyLength) {
            swapUsageHistory.shift()
        }
    }
    function updateCpuUsageHistory() {
        cpuUsageHistory = [...cpuUsageHistory, cpuUsage]
        if (cpuUsageHistory.length > historyLength) {
            cpuUsageHistory.shift()
        }
    }
    function updateCpuWaitHistory() {
        cpuWaitHistory = [...cpuWaitHistory, cpuWait]
        if (cpuWaitHistory.length > historyLength) {
            cpuWaitHistory.shift()
        }
    }
    function updateGpuUsageHistory() {
        gpuUsageHistory = [...gpuUsageHistory, gpuUsage]
        if (gpuUsageHistory.length > historyLength) {
            gpuUsageHistory.shift()
        }
    }
    function updateHistories() {
        updateMemoryUsageHistory()
        updateSwapUsageHistory()
        updateCpuWaitHistory()
        updateCpuUsageHistory()
        updateGpuUsageHistory()
    }

	Timer {
		interval: 1
        running: true 
        repeat: true
		onTriggered: {
            // Reload files
            fileMeminfo.reload()
            fileStat.reload()

            // Parse memory and swap usage
            const textMeminfo = fileMeminfo.text()
            memoryTotal = Number(textMeminfo.match(/MemTotal: *(\d+)/)?.[1] ?? 1)
            memoryFree = Number(textMeminfo.match(/MemAvailable: *(\d+)/)?.[1] ?? 0)
            swapTotal = Number(textMeminfo.match(/SwapTotal: *(\d+)/)?.[1] ?? 1)
            swapFree = Number(textMeminfo.match(/SwapFree: *(\d+)/)?.[1] ?? 0)

            // Parse CPU usage
            const textStat = fileStat.text()
            const cpuLine = textStat.match(/^cpu\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)/)
            if (cpuLine) {
                const stats = cpuLine.slice(1).map(Number)
                const total = stats.reduce((a, b) => a + b, 0)
                const idle = stats[3]
                const wait = stats[4]

                if (previousCpuStats) {
                    const totalDiff = total - previousCpuStats.total
                    const idleDiff = idle - previousCpuStats.idle
                    cpuWait = totalDiff > 0 ? Math.max(0, wait - previousCpuStats.wait) / totalDiff : 0
                    cpuUsage = totalDiff > 0 ? Math.max(0, 1 - idleDiff / totalDiff - cpuWait) : 0
                }

                previousCpuStats = { total, idle, wait }
            }

            // Per-core lines: cpu0 .. cpuN
            const coreLines = textStat.match(/^cpu\d+\s+.*$/gm) ?? []
            const nextCoreStats = []
            const nextCoreUsage = []
            const nextCoreWait = []
            for (let i = 0; i < coreLines.length; i++) {
                const stats = coreLines[i].trim().split(/\s+/).slice(1).map(Number)
                const total = stats.reduce((a, b) => a + b, 0)
                const idle = stats[3]
                const wait = stats[4]
                const prev = previousCoreStats[i]
                if (prev) {
                    const totalDiff = total - prev.total
                    const idleDiff = idle - prev.idle
                    const waitShare = totalDiff > 0 ? Math.max(0, wait - prev.wait) / totalDiff : 0
                    nextCoreWait.push(waitShare)
                    nextCoreUsage.push(totalDiff > 0 ? Math.max(0, 1 - idleDiff / totalDiff - waitShare) : 0)
                } else {
                    nextCoreWait.push(0)
                    nextCoreUsage.push(0)
                }
                nextCoreStats.push({ total, idle, wait })
            }
            previousCoreStats = nextCoreStats
            cpuCoreWait = nextCoreWait
            cpuCoreUsage = nextCoreUsage

            root.updateHistories()
            interval = Config.options?.resources?.updateInterval ?? 3000
        }
	}

	FileView { id: fileMeminfo; path: "/proc/meminfo" }
    FileView { id: fileStat; path: "/proc/stat" }

    // intel_gpu_top -l: one line per sample -> req act irq rc6 gpuW pkgW then (busy sema wait) per engine.
    // Needs cap_perfmon on the binary (setcap cap_perfmon+ep /usr/bin/intel_gpu_top).
    Process {
        id: gpuTopProc
        environment: ({ LANG: "C", LC_ALL: "C" })
        command: ["intel_gpu_top", "-l", "-s", String(Config.options?.resources?.updateInterval ?? 3000)]
        running: true
        stdout: SplitParser {
            onRead: line => {
                const cols = line.trim().split(/\s+/).map(Number)
                if (cols.length < 9 || cols.some(isNaN)) return
                root.gpuAvailable = true
                root.gpuFreqMhz = cols[1]
                root.gpuPowerW = cols[4]
                let busy = 0
                for (let i = 6; i < cols.length; i += 3) busy = Math.max(busy, cols[i])
                root.gpuUsage = busy / 100
            }
        }
        onExited: root.gpuAvailable = false
    }

    Process {
        id: findCpuMaxFreqProc
        environment: ({
            LANG: "C",
            LC_ALL: "C"
        })
        command: ["bash", "-c", "lscpu | grep 'CPU max MHz' | awk '{print $4}'"]
        running: true
        stdout: StdioCollector {
            id: outputCollector
            onStreamFinished: {
                root.maxAvailableCpuString = (parseFloat(outputCollector.text) / 1000).toFixed(0) + " GHz"
            }
        }
    }
}
