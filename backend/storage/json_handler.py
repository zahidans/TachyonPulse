import json
def save_records(records,filename):
    with open(filename,"w")as file:
        json.dump(records,file,indent=4)
def load_records(filename):
    with open(filename,"r")as file:
     records=json.load(file) 
from backend.models.record_model import data
save_records([data],"samples.json")
loaded_data=load_records("samples.json")
print(loaded_data)
