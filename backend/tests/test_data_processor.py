from backend.processor.data_processor import remove_empty_frames,normalize_timestamps
import time
def test_remove_empty_frames():
    records=[
        {"function":"main"},
        {"function":""},
        {"function":"collect_sample"},
        {"name":"missing function"},
        "invalid record"
    ]
    result=remove_empty_frames(records)

    assert len(result)==2
    assert result[0]["function"]=="main"
    assert result[1]["function"]=="collect_sample"

def test_normalize_timestamps():
    current_time=time.time()

    records=[
       {"timestamp":current_time},
       {"timestamp":"invalid"},
       {"timestamp":current_time+1000},
       {"timestamp":True},
       {"timestamp":"missing timestamp"},
       "invalid record"
    ]    
    result=normalize_timestamps(records)

    assert len(result)==1
    assert result[0]["timestamp"]==current_time