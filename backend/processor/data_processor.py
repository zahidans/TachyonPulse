import time 
def remove_empty_frames(records):
    cleaned_records=[]

    for record in records:
        if isinstance(record,dict) and isinstance(record.get("function"),str) and record["function"].strip():
            cleaned_records.append(record)
    return cleaned_records
 
def normalize_timestamps(records):
    current_time=time.time()
    normalized_records=[]

    for record in records:
        if not isinstance(record,dict):
            continue
        timestamp=record.get("timestamp")
        if isinstance(timestamp,(int,float)) and not isinstance(timestamp,bool) and timestamp<= current_time:
            normalized_records.append(record)
    return normalized_records
if __name__=="__main__":
    records=[
        {"function":"main"},
        {"function":""},
        {"function":"collect_sample"},
        {"function":""},
        {"function":""},
        {"name":"missing function"},
        "invalid record"  
    ] 
    result=remove_empty_frames(records)
    print(result)  
    timestamp_records=[
        {"timestamp":time.time()},
        {"timestamp":"invalid"},
        {"timestamp":time.time() + 1000},
        {"timestamp":True},
        {"name":"missing timestamp"},
        "invalid record"
    ]       
    normalized=normalize_timestamps(timestamp_records)
    print("Normalized Records:",normalized)