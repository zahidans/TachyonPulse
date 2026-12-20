from dataclasses import dataclass,asdict
@dataclass
class SampleRecords:
    pid:int
    thread_id:int
    timestamp:float
    function:str
    filename:str
    line_number:int
    cpu_usage:float
    memory_usage:int

