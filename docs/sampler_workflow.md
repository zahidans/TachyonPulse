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

##FUNCTION REFERENCE
1.Process Collector
function:get_process_info(pid)
purpose:collects basic process information
2.Thread Collector
function:get_thread_info(pid)
purpose:collects thread IDs and CPU times
3.Stack trace Collector
function:get_stack_info()
purpose:collects stack trace of threads in the current Python process.
4.Metrics Collector
function:get_process_metrics(pid)
purpose:collects CPU usage and memory information
5.JSON Handler
function:save_records(records,filename),load_records(filename)
purpose:Saves records to a JSON file and  loads them back
6.Sampler
function:collect_sample(pid),run_sampler(pid,interval,total_sample)
purpose:collects profiling data and runs repeated sampling at a fixed interval.












-