#SAMPLER WORKFLOW
## OVERVIEW
The sampler is responsible for collecting profiling data from a python process by combining information from different collectors.

It collects process information,thread information,stack traces,and CPU and memory metrics.

The collected data is then converted into structured records and saved in JSON file named samples.json.

##COLLECTORS USED
1.Process Collector
  -Collect process ID ,name,status,start time,and command line.

2.Thread Collector
  -Collects thread IDs,user CPU time,and system CPU time.

3.Stack Collector
  -Collects function names,filesnames,and line number from stack traces.

4.Metrics Collector
  -Collects CPU usage,memory usage(RSS),and timestamp.

##DATA PROCESSING FLOW
1. The sampler recives a process ID(PID).
2.It validates that the PID belongsto the current process.
3.It calls all four collector to gather profiling data.
4.It matches thread IDs from thread and stack information.
5.It converts stack frames into structured SampleRecords.
6.It combines all collected information into a snapshot.
7.It saves the snapshot in smaples.json.

##OUTPUT
The sampler combines profiling data into a single snapshot and save it in samples.json.

The snapshot contains:
-Process information
-Thread information
-CPU and memory metrics
-Structured stack records
