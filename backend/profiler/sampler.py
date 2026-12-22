import os
import time
from dataclasses import asdict
from backend.collector.process_collector import get_process_info
from backend.collector.thread_collector import get_thread_info
from backend.collector.stack_collector import get_stack_info
from backend.collector.metrics_collector import get_process_metrics
from backend.models.record_model import SampleRecords
from backend.storage.json_handler import save_records
def collect_sample(pid):
    if pid !=os.getpid():
        return {"error":"Current stack collector supports only this process"}
    process_info=get_process_info(pid)
    if "error" in process_info:
        return process_info
    thread_info=get_thread_info(pid)
    if "error" in thread_info:
        return thread_info
    stack_info=get_stack_info()
    if "error" in stack_info:
        return stack_info
    metrics=get_process_metrics(pid)
    if"error" in metrics:
        return metrics
    valid_thread_ids={
        thread["thread_id"]
        for thread in thread_info['threads']
    }
    records=[]
    for thread in stack_info["threads"]:
        thread_id=thread["thread_id"]
        if thread_id not in valid_thread_ids:
            continue
        for frame in thread["stack"]:
            record=SampleRecords(
                pid=pid,
                thread_id=thread_id,
                timestamp=metrics["timestamp"],
                function=frame["function"],
                filename=frame["filename"],
                line_number=frame["line_number"],
                cpu_usage=metrics["cpu_usage"],
memory_usage=metrics["memory_usage"]                
            )
            records.append(asdict(record))
    snapshot={
        "process_info":process_info,
        "thread_info":thread_info,
        "metrics":metrics,
        "records":records
    }
    save_records(snapshot,"samples.json")
    return snapshot
def run_sampler(pid,interval=2,total_samples=3):
    all_samples=[]
    for i in range(total_samples):
        sample=collect_sample(pid)
        if "error" in sample:
            return sample
        all_samples.append(sample)
        if i<total_samples-1:
            time.sleep(interval)
    save_records(all_samples,"samples.json")
    return all_samples
if __name__=="__main__":
    current_pid=os.getpid()
    result=run_sampler(current_pid)
    print(result)