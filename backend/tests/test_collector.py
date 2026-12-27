import os
from backend.collector.process_collector import get_process_info 
from backend.collector.thread_collector import get_thread_info
from backend.collector.stack_collector import get_stack_info
from backend.collector.metrics_collector import get_process_metrics
from backend.profiler.sampler import run_sampler
from backend.storage.json_handler import save_records,load_records


def test_process_info():
    pid=os.getpid()
    result=get_process_info(pid)

    assert result["pid"]==pid
    assert "name" in result
    assert "status" in result

def test_thread_info():
    pid=os.getpid()
    result=get_thread_info(pid)

    assert result["pid"]==pid
    assert "threads" in result 
    assert len(result["threads"])> 0

def test_stack_info():
    result=get_stack_info()

    assert "threads" in result
    assert len(result["threads"])>0

def test_process_metrics():
    pid=os.getpid()
    result=get_process_metrics(pid)

    assert result["pid"]==pid
    assert "cpu_usage" in result
    assert "memory_usage" in result
    assert "timestamp" in result

def test_run_sampler():
    pid=os.getpid()
    result=run_sampler(pid,interval=0,total_samples=2)

    assert len(result)==2
    assert"records"in result[0]
    assert"process_info"in result[0]
    assert"metrics"in result[0]

def test_json_save_load(tmp_path):
    file_path=tmp_path/"test_data.json"
    records=[{"pid":123,"function":"main"}]

    save_records(records,str(file_path))
    loaded=load_records(str(file_path))

    assert loaded==records 

def test_sampler_invalid_pid():
    result=run_sampler(-1,interval=0,total_samples=1)

    assert "error" in result