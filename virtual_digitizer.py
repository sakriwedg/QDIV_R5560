
import numpy as np
import time
import random
import config # python file with QDIV_gui configuration parameters (file located in QDIV_gui folder) 

# Virtual digitizer class for GUI debug mode

class debug_mode_digitizer:
    def __init__(self):            
        self.ADC_sampling_freq=120E6 #MHz
        self.sampling_rate=1/self.ADC_sampling_freq
        self.ADC_input_range=2 #V
        self.ADC_bit_depth=14
        self.filter_output_bit_depth=16
        self.mV_per_ADU=self.ADC_input_range*1000/2**self.ADC_bit_depth
        self.custom_packet_buffer_size=1024
    
    def set_registers(self,registers_table):
        pass

    def reset_pulse_height_spectrum(self,tube_number):
        pass

    def read_pulse_height_spectrum(self,tube_number):
        bins = []
        phs = []
        buf_info_valid_bins=self.custom_packet_buffer_size
        buf_data=np.random.randint(100,size=buf_info_valid_bins)
        for index in range(buf_info_valid_bins):
            bins.append(index)
            phs.append(buf_data[index])
        return(bins,np.array(phs))

    def read_scope_traces(self,scope_settings):
        channels=4
        samples=self.custom_packet_buffer_size
        analog_traces = np.zeros([channels,samples])
        digital_traces = np.zeros([channels,samples])
        for i in range(4):
            analog_traces[i]=50*np.random.poisson(lam=0.1+i,size=samples)+i
            digital_traces[i]=np.random.randint(2,size=samples)+i
        analog_time_axis=1E6*np.arange(self.custom_packet_buffer_size)/(self.ADC_sampling_freq)
        res_osc=0
        return(res_osc,analog_time_axis,analog_traces,digital_traces)
        
    def configure_data_read_out(self):
        pass
    
    def start_data_read_out(self):
        return time.time()

    def stop_data_read_out(self):
        return time.time()

    def read_data(self):
        nb_of_events=100
        channel_list=[]
        energy_A_list=[]
        energy_B_list=[]
        timestamp_list=[]
        buffer_read_time=time.time()
        [channel_list.append(random.randint(0, config.det.nb_of_tubes-1)) for n in range(nb_of_events)]
        [energy_A_list.append(random.randint(0, 2**self.filter_output_bit_depth-1)) for n in range(nb_of_events)]
        [energy_B_list.append(random.randint(0, 2**self.filter_output_bit_depth-1)) for n in range(nb_of_events)]
        [timestamp_list.append(time.time()) for n in range(nb_of_events)]
        return(timestamp_list,channel_list,energy_A_list,energy_B_list,buffer_read_time)